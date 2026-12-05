const COMMANDS: &[&str] = &[
    "get_boot_state",
    "retry_boot",
    "pick_audio_file",
    "pick_folder",
    "save_url_to_file",
    "reveal_path",
];

fn main() {
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(COMMANDS)),
    )
    .expect("failed to run tauri-build");
}
