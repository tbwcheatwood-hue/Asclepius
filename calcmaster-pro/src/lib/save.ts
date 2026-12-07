// Saving files: the Tauri build opens a native save dialog and writes bytes via
// a Rust command; a browser preview falls back to a download link.

export type SaveResult = "saved" | "cancelled" | "downloaded";

const MIME_BY_EXT: Record<string, string> = {
  png: "image/png",
  svg: "image/svg+xml",
  pdf: "application/pdf",
  csv: "text/csv",
  txt: "text/plain"
};

function extensionOf(filename: string): string {
  const idx = filename.lastIndexOf(".");
  return idx >= 0 ? filename.slice(idx + 1).toLowerCase() : "";
}

async function blobToBase64(blob: Blob): Promise<string> {
  const bytes = new Uint8Array(await blob.arrayBuffer());
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export async function saveFile(
  filename: string,
  data: Blob | string
): Promise<SaveResult> {
  const ext = extensionOf(filename);
  const mime = MIME_BY_EXT[ext] ?? "application/octet-stream";
  const blob = typeof data === "string" ? new Blob([data], { type: mime }) : data;

  if (isTauri()) {
    try {
      const [{ save }, { invoke }] = await Promise.all([
        import("@tauri-apps/plugin-dialog"),
        import("@tauri-apps/api/core")
      ]);
      const path = await save({
        defaultPath: filename,
        filters: [{ name: ext.toUpperCase(), extensions: [ext] }]
      });
      if (!path) return "cancelled";
      const base64 = await blobToBase64(blob);
      await invoke("save_file_base64", { path, data: base64 });
      return "saved";
    } catch (error) {
      // In the packaged app a "download" lands somewhere the user did not pick
      // (or nowhere at all in the webview), so report the failure instead of
      // pretending the export worked.
      throw new Error(
        `Could not save ${filename}: ${error instanceof Error ? error.message : String(error)}`
      );
    }
  }

  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
  return "downloaded";
}
