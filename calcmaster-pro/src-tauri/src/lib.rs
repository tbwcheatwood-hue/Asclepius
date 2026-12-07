use base64::{engine::general_purpose::STANDARD, Engine};

/// Writes exported graph bytes (base64 payload) to a path chosen in the native
/// save dialog. Keeping the write in Rust avoids filesystem-scope juggling and
/// keeps the path out of the webview beyond the dialog result.
#[tauri::command]
fn save_file_base64(path: String, data: String) -> Result<(), String> {
    let bytes = STANDARD.decode(data).map_err(|error| error.to_string())?;
    write_bytes(&path, &bytes)
}

fn write_bytes(path: &str, bytes: &[u8]) -> Result<(), String> {
    std::fs::write(path, bytes).map_err(|error| error.to_string())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![save_file_base64])
        .run(tauri::generate_context!())
        .expect("error while running CalcMaster Pro");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn base64_payload_is_written_to_disk() {
        let path = std::env::temp_dir().join("calcmaster-save-test.svg");
        let payload = STANDARD.encode(b"<svg xmlns=\"http://www.w3.org/2000/svg\"/>");
        save_file_base64(path.to_string_lossy().into_owned(), payload).expect("save should succeed");
        let read = std::fs::read(&path).expect("file should exist");
        assert!(read.starts_with(b"<svg"));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn invalid_base64_is_rejected() {
        let path = std::env::temp_dir().join("calcmaster-save-invalid.svg");
        let result = save_file_base64(
            path.to_string_lossy().into_owned(),
            "!!! not base64 !!!".to_string(),
        );
        assert!(result.is_err());
        assert!(!path.exists());
    }
}
