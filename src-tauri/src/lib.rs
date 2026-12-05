use serde::Serialize;
use std::fs;
use std::io::{BufRead, BufReader, copy};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager, RunEvent, State};
use url::Url;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Clone, Serialize, Default)]
pub struct BootState {
    pub message: String,
    pub logs: Vec<String>,
    pub url: Option<String>,
    pub error: bool,
    pub running: bool,
}

struct SharedBackend {
    boot: BootState,
    child: Option<Child>,
    #[cfg(windows)]
    job_object: Option<WinJobObject>,
}

#[cfg(windows)]
struct WinJobObject(windows_sys::Win32::Foundation::HANDLE);

#[cfg(windows)]
unsafe impl Send for WinJobObject {}
#[cfg(windows)]
unsafe impl Sync for WinJobObject {}

#[cfg(windows)]
impl WinJobObject {
    fn new_kill_on_close() -> Option<Self> {
        use std::mem::zeroed;
        use std::ptr::null;
        use windows_sys::Win32::System::JobObjects::{
            CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
            JobObjectExtendedLimitInformation, SetInformationJobObject,
        };

        unsafe {
            let job = CreateJobObjectW(null(), null());
            if job.is_null() {
                return None;
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = SetInformationJobObject(
                job,
                JobObjectExtendedLimitInformation,
                &info as *const _ as *const _,
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
            if ok == 0 {
                windows_sys::Win32::Foundation::CloseHandle(job);
                return None;
            }
            Some(Self(job))
        }
    }

    fn assign(&self, child: &Child) {
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::System::JobObjects::AssignProcessToJobObject;
        unsafe {
            let _ = AssignProcessToJobObject(self.0, child.as_raw_handle() as _);
        }
    }
}

#[cfg(windows)]
impl Drop for WinJobObject {
    fn drop(&mut self) {
        unsafe {
            if !self.0.is_null() {
                windows_sys::Win32::Foundation::CloseHandle(self.0);
            }
        }
    }
}

type BackendHandle = Arc<Mutex<SharedBackend>>;

fn apply_no_window(cmd: &mut Command) {
    #[cfg(windows)]
    {
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    #[cfg(not(windows))]
    {
        let _ = cmd;
    }
}

fn update_boot(app: &AppHandle, state: &BackendHandle, msg: Option<&str>, log_line: Option<String>, err: bool) {
    let snapshot = {
        let mut guard = state.lock().unwrap();
        if let Some(m) = msg {
            guard.boot.message = m.to_string();
        }
        if let Some(line) = log_line {
            let trimmed = line.trim().to_string();
            if !trimmed.is_empty() {
                guard.boot.logs.push(trimmed);
                if guard.boot.logs.len() > 60 {
                    let excess = guard.boot.logs.len() - 60;
                    guard.boot.logs.drain(0..excess);
                }
            }
        }
        guard.boot.error = err;
        if err {
            guard.boot.running = false;
        }
        guard.boot.clone()
    };
    let _ = app.emit("boot-state", snapshot);
}

fn find_dev_repo_root() -> Option<PathBuf> {
    // Check parent of CARGO_MANIFEST_DIR in dev builds, or walk up from current_dir
    let manifest_parent = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .map(|p| p.to_path_buf());
    if let Some(root) = manifest_parent {
        if root.join("pyproject.toml").is_file() && root.join("app").join("desktop_server.py").is_file() {
            return Some(root);
        }
    }
    if let Ok(mut cur) = std::env::current_dir() {
        for _ in 0..4 {
            if cur.join("pyproject.toml").is_file() && cur.join("app").join("desktop_server.py").is_file() {
                return Some(cur);
            }
            if !cur.pop() {
                break;
            }
        }
    }
    None
}

fn venv_python_path(venv_dir: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        venv_dir.join("Scripts").join("python.exe")
    }
    #[cfg(not(windows))]
    {
        venv_dir.join("bin").join("python")
    }
}

fn has_nvidia_gpu() -> bool {
    let mut cmd = Command::new("nvidia-smi");
    cmd.args(["--query-gpu=name", "--format=csv,noheader"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    apply_no_window(&mut cmd);
    match cmd.output() {
        Ok(out) => out.status.success() && !String::from_utf8_lossy(&out.stdout).trim().is_empty(),
        Err(_) => false,
    }
}

fn copy_dir_recursive(src: &Path, dst: &Path) -> Result<(), String> {
    fs::create_dir_all(dst).map_err(|e| format!("Falha ao criar pasta {:?}: {}", dst, e))?;
    for entry in fs::read_dir(src).map_err(|e| format!("Falha ao ler {:?}: {}", src, e))? {
        let entry = entry.map_err(|e| e.to_string())?;
        let ty = entry.file_type().map_err(|e| e.to_string())?;
        let dst_path = dst.join(entry.file_name());
        if ty.is_dir() {
            copy_dir_recursive(&entry.path(), &dst_path)?;
        } else {
            fs::copy(entry.path(), &dst_path)
                .map_err(|e| format!("Falha ao copiar {:?}: {}", entry.path(), e))?;
        }
    }
    Ok(())
}

struct PreparedRuntime {
    python_exe: PathBuf,
    work_dir: PathBuf,
    bin_dir: Option<PathBuf>,
    app_data_dir: Option<PathBuf>,
}

fn prepare_runtime(app: &AppHandle, state: &BackendHandle) -> Result<PreparedRuntime, String> {
    // 1. Source checkout / Dev mode: use existing .venv directly
    if cfg!(debug_assertions) {
        if let Some(repo_root) = find_dev_repo_root() {
            let py = venv_python_path(&repo_root.join(".venv"));
            if py.is_file() {
                let bin_dir = repo_root.join("bin");
                return Ok(PreparedRuntime {
                    python_exe: py,
                    work_dir: repo_root,
                    bin_dir: bin_dir.is_dir().then_some(bin_dir),
                    app_data_dir: None,
                });
            }
        }
    }

    // 2. Installed Desktop Mode: unpack/sync resources_bundle into %LOCALAPPDATA%\EscriTab\runtime
    let resource_root = app
        .path()
        .resource_dir()
        .map_err(|e| format!("Não foi possível localizar resource_dir: {}", e))?
        .join("resources_bundle");

    if !resource_root.join("backend").is_dir() {
        // Fallback if launched directly from target/release inside repo without installer
        if let Some(repo_root) = find_dev_repo_root() {
            let py = venv_python_path(&repo_root.join(".venv"));
            if py.is_file() {
                return Ok(PreparedRuntime {
                    python_exe: py,
                    work_dir: repo_root,
                    bin_dir: None,
                    app_data_dir: None,
                });
            }
        }
        return Err("Recursos empacotados não encontrados (resources_bundle/backend).".into());
    }

    let app_data = app
        .path()
        .app_local_data_dir()
        .unwrap_or_else(|_| std::env::temp_dir().join("EscriTab"));
    // Normalize folder name to clean %LOCALAPPDATA%\EscriTab on Windows
    let app_data = app_data
        .parent()
        .map(|p| p.join("EscriTab"))
        .unwrap_or(app_data);
    let runtime_dir = app_data.join("runtime");
    fs::create_dir_all(&runtime_dir)
        .map_err(|e| format!("Não foi possível criar pasta de runtime {:?}: {}", runtime_dir, e))?;

    let bundle_stamp = fs::read_to_string(resource_root.join("bundle_stamp.txt")).unwrap_or_default();
    let installed_stamp_file = runtime_dir.join("bundle_stamp.txt");
    let current_stamp = fs::read_to_string(&installed_stamp_file).unwrap_or_default();
    let bundle_changed = bundle_stamp.trim() != current_stamp.trim() || !runtime_dir.join("app").is_dir();

    if bundle_changed {
        update_boot(app, state, Some("Atualizando arquivos internos do EscriTab…"), None, false);
        let dst_app = runtime_dir.join("app");
        if dst_app.exists() {
            let _ = fs::remove_dir_all(&dst_app);
        }
        copy_dir_recursive(&resource_root.join("backend"), &runtime_dir)?;

        // If user machine has no NVIDIA GPU, strip CUDA-only index so uv installs lightweight CPU PyTorch
        if !has_nvidia_gpu() {
            let pyproj = runtime_dir.join("pyproject.toml");
            if let Ok(txt) = fs::read_to_string(&pyproj) {
                let filtered: String = txt
                    .lines()
                    .filter(|l| !l.trim_start().starts_with("torch = [{ index = \"pytorch-cu128\""))
                    .collect::<Vec<_>>()
                    .join("\n");
                let _ = fs::write(&pyproj, filtered);
            }
        }
    }

    let bin_dir = resource_root.join("bin");
    let venv_py = venv_python_path(&runtime_dir.join(".venv"));
    if !venv_py.is_file() || bundle_changed {
        let uv_exe = if cfg!(windows) {
            bin_dir.join("uv.exe")
        } else {
            bin_dir.join("uv")
        };
        let uv_cmd_path = if uv_exe.is_file() { uv_exe } else { PathBuf::from("uv") };

        update_boot(
            app,
            state,
            Some("Preparando ambiente Python 3.11 e modelos base (apenas na 1ª abertura)…"),
            Some("Executando uv sync --no-dev --python 3.11…".into()),
            false,
        );

        let mut cmd = Command::new(&uv_cmd_path);
        cmd.current_dir(&runtime_dir)
            .args(["sync", "--no-dev", "--python", "3.11"])
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        apply_no_window(&mut cmd);

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("Falha ao iniciar o gerenciador uv ({:?}): {}", uv_cmd_path, e))?;

        if let Some(stderr) = child.stderr.take() {
            let app_clone = app.clone();
            let state_clone = state.clone();
            thread::spawn(move || {
                let reader = BufReader::new(stderr);
                for line in reader.lines().map_while(Result::ok) {
                    update_boot(&app_clone, &state_clone, None, Some(line), false);
                }
            });
        }

        let status = child
            .wait()
            .map_err(|e| format!("Erro aguardando uv sync: {}", e))?;
        if !status.success() {
            return Err(format!("uv sync falhou (código {:?}). Verifique sua conexão na 1ª execução.", status.code()));
        }
        let _ = fs::write(&installed_stamp_file, bundle_stamp);
    }

    if !venv_py.is_file() {
        return Err(format!("Python não encontrado após preparação em {:?}", venv_py));
    }

    Ok(PreparedRuntime {
        python_exe: venv_py,
        work_dir: runtime_dir,
        bin_dir: bin_dir.is_dir().then_some(bin_dir),
        app_data_dir: Some(app_data),
    })
}

fn spawn_backend_thread(app: AppHandle, state: BackendHandle) {
    {
        let mut guard = state.lock().unwrap();
        if guard.boot.running {
            return;
        }
        guard.boot.running = true;
        guard.boot.error = false;
        guard.boot.message = "Iniciando o motor de áudio e IA…".into();
    }

    thread::spawn(move || {
        let prepared = match prepare_runtime(&app, &state) {
            Ok(p) => p,
            Err(err) => {
                update_boot(&app, &state, Some("Falha ao preparar o motor Python"), Some(err), true);
                return;
            }
        };

        update_boot(&app, &state, Some("Subindo servidor local do EscriTab…"), None, false);

        let parent_pid = std::process::id();
        let mut cmd = Command::new(&prepared.python_exe);
        cmd.current_dir(&prepared.work_dir)
            .args([
                "-m",
                "app.desktop_server",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--parent-pid",
                &parent_pid.to_string(),
            ])
            .env("PYTHONUTF8", "1")
            .env("ESCRITAB_PYTHON", &prepared.python_exe)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        if let Some(bin) = &prepared.bin_dir {
            cmd.env("ESCRITAB_BIN_DIR", bin);
        }
        if let Some(app_data) = &prepared.app_data_dir {
            cmd.env("ESCRITAB_APP_DATA", app_data);
            cmd.env("ESCRITAB_DESKTOP_INSTALLED", "1");
        }
        apply_no_window(&mut cmd);

        let mut child = match cmd.spawn() {
            Ok(c) => c,
            Err(e) => {
                update_boot(
                    &app,
                    &state,
                    Some("Não foi possível iniciar o servidor Python"),
                    Some(format!("{:?}: {}", prepared.python_exe, e)),
                    true,
                );
                return;
            }
        };

        let stdout = child.stdout.take();
        let stderr = child.stderr.take();

        {
            let mut guard = state.lock().unwrap();
            #[cfg(windows)]
            if let Some(job) = &guard.job_object {
                job.assign(&child);
            }
            guard.child = Some(child);
        }

        if let Some(err_pipe) = stderr {
            let app_err = app.clone();
            let state_err = state.clone();
            thread::spawn(move || {
                let reader = BufReader::new(err_pipe);
                for line in reader.lines().map_while(Result::ok) {
                    update_boot(&app_err, &state_err, None, Some(line), false);
                }
            });
        }

        let mut ready_url: Option<String> = None;
        if let Some(out_pipe) = stdout {
            let reader = BufReader::new(out_pipe);
            for line in reader.lines().map_while(Result::ok) {
                if let Ok(val) = serde_json::from_str::<serde_json::Value>(&line) {
                    if val.get("event").and_then(|v| v.as_str()) == Some("ready") {
                        if let Some(u) = val.get("url").and_then(|v| v.as_str()) {
                            ready_url = Some(u.to_string());
                            break;
                        }
                    }
                }
                update_boot(&app, &state, None, Some(line), false);
            }
        }

        match ready_url {
            Some(url_str) => {
                {
                    let mut guard = state.lock().unwrap();
                    guard.boot.url = Some(url_str.clone());
                    guard.boot.message = "Pronto! Abrindo o estúdio…".into();
                }
                let _ = app.emit("boot-state", state.lock().unwrap().boot.clone());
                if let (Some(win), Ok(parsed)) = (app.get_webview_window("main"), Url::parse(&url_str)) {
                    thread::sleep(Duration::from_millis(80));
                    let _ = win.navigate(parsed);
                }
            }
            None => {
                update_boot(
                    &app,
                    &state,
                    Some("O servidor Python encerrou antes de ficar pronto."),
                    None,
                    true,
                );
            }
        }
    });
}

// ---------- Tauri Commands ----------

#[tauri::command]
fn get_boot_state(state: State<'_, BackendHandle>) -> BootState {
    state.lock().unwrap().boot.clone()
}

#[tauri::command]
fn retry_boot(app: AppHandle, state: State<'_, BackendHandle>) {
    {
        let mut guard = state.lock().unwrap();
        if let Some(mut c) = guard.child.take() {
            let _ = c.kill();
        }
        guard.boot.running = false;
        guard.boot.error = false;
        guard.boot.url = None;
    }
    spawn_backend_thread(app, state.inner().clone());
}

#[tauri::command]
async fn pick_audio_file() -> Option<String> {
    tauri::async_runtime::spawn_blocking(|| {
        rfd::FileDialog::new()
            .set_title("Selecionar música (EscriTab)")
            .add_filter("Áudio", &["mp3", "wav", "flac", "ogg", "m4a"])
            .pick_file()
            .map(|p| p.to_string_lossy().to_string())
    })
    .await
    .ok()
    .flatten()
}

#[tauri::command]
async fn pick_folder(title: Option<String>) -> Option<String> {
    tauri::async_runtime::spawn_blocking(move || {
        let mut dlg = rfd::FileDialog::new();
        if let Some(t) = title {
            dlg = dlg.set_title(&t);
        }
        dlg.pick_folder().map(|p| p.to_string_lossy().to_string())
    })
    .await
    .ok()
    .flatten()
}

#[tauri::command]
async fn save_url_to_file(url: String, suggested_name: String) -> Result<bool, String> {
    let parsed = Url::parse(&url).map_err(|e| format!("URL inválida: {}", e))?;
    let host = parsed.host_str().unwrap_or_default();
    if host != "127.0.0.1" && host != "localhost" {
        return Err("Apenas downloads do servidor local são permitidos.".into());
    }

    tauri::async_runtime::spawn_blocking(move || {
        let ext = Path::new(&suggested_name)
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or("")
            .to_lowercase();

        let mut dlg = rfd::FileDialog::new().set_file_name(&suggested_name);
        if !ext.is_empty() {
            let label = match ext.as_str() {
                "gp5" => "Guitar Pro 5",
                "musicxml" | "xml" => "MusicXML",
                "mid" | "midi" => "Arquivo MIDI",
                "qtab" => "Pacote VstCam (.qtab)",
                "txt" => "Tablatura ASCII",
                _ => "Arquivo",
            };
            dlg = dlg.add_filter(label, &[ext.as_str()]);
        }

        let Some(dest_path) = dlg.save_file() else {
            return Ok(false);
        };

        let client = reqwest::blocking::Client::builder()
            .timeout(Duration::from_secs(300))
            .build()
            .map_err(|e| e.to_string())?;

        let mut resp = client.get(&url).send().map_err(|e| format!("Erro ao baixar arquivo: {}", e))?;
        if !resp.status().is_success() {
            let status = resp.status();
            let body = resp.text().unwrap_or_default();
            return Err(format!("Falha ao gerar arquivo ({}): {}", status, body));
        }

        let mut file = fs::File::create(&dest_path)
            .map_err(|e| format!("Não foi possível gravar em {:?}: {}", dest_path, e))?;
        copy(&mut resp, &mut file).map_err(|e| format!("Erro ao salvar dados: {}", e))?;
        Ok(true)
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
fn reveal_path(path: String) -> Result<(), String> {
    let target = PathBuf::from(&path);
    let folder = if target.is_file() {
        target.parent().map(|p| p.to_path_buf()).unwrap_or(target)
    } else {
        let _ = fs::create_dir_all(&target);
        target
    };

    #[cfg(windows)]
    {
        Command::new("explorer.exe")
            .arg(&folder)
            .spawn()
            .map_err(|e| format!("Não foi possível abrir o Explorer: {}", e))?;
    }
    #[cfg(target_os = "macos")]
    {
        Command::new("open")
            .arg(&folder)
            .spawn()
            .map_err(|e| e.to_string())?;
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        Command::new("xdg-open")
            .arg(&folder)
            .spawn()
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

pub fn run() {
    let shared = Arc::new(Mutex::new(SharedBackend {
        boot: BootState {
            message: "Iniciando o motor de áudio e IA…".into(),
            ..Default::default()
        },
        child: None,
        #[cfg(windows)]
        job_object: WinJobObject::new_kill_on_close(),
    }));

    let shared_for_setup = shared.clone();
    let shared_for_exit = shared.clone();

    let app = tauri::Builder::default()
        .manage(shared)
        .invoke_handler(tauri::generate_handler![
            get_boot_state,
            retry_boot,
            pick_audio_file,
            pick_folder,
            save_url_to_file,
            reveal_path,
        ])
        .setup(move |app| {
            spawn_backend_thread(app.handle().clone(), shared_for_setup.clone());
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building EscriTab Tauri application");

    app.run(move |_app_handle, event| {
        if matches!(event, RunEvent::Exit) {
            if let Ok(mut guard) = shared_for_exit.lock() {
                if let Some(mut child) = guard.child.take() {
                    let _ = child.kill();
                    let _ = child.wait();
                }
            }
        }
    });
}
