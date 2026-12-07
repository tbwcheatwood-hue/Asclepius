// Saving files: the Tauri build opens a native save dialog and writes bytes via
// a Rust command; a browser preview falls back to a download link.

export type SaveResult = "saved" | "cancelled" | "downloaded";

const MIME_BY_EXT: Record<string, string> = {
  png: "image/png",
  svg: "image/svg+xml",
  pdf: "application/pdf",
  csv: "text/csv",
  txt: "text/plain",
  json: "application/json"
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

const MAX_TEXT_BYTES = 5_000_000;

/**
 * Opens a text file: a native dialog plus a Rust read in the desktop build, a
 * file input in the browser. Returns null when the user cancels.
 */
export async function openTextFile(options: {
  extensions: string[];
}): Promise<{ name: string; text: string } | null> {
  if (isTauri()) {
    const { open } = await import("@tauri-apps/plugin-dialog");
    const { invoke } = await import("@tauri-apps/api/core");
    const path = await open({
      multiple: false,
      filters: [{ name: "CalcMaster workspace", extensions: options.extensions }]
    });
    if (!path || typeof path !== "string") return null;
    const text = await invoke<string>("read_text_file", { path });
    const name = path.split(/[\\/]/).pop() ?? "workspace.calcmaster.json";
    return { name, text };
  }

  return new Promise<{ name: string; text: string } | null>((resolve, reject) => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = options.extensions.map((ext) => `.${ext}`).join(",");
    input.style.display = "none";
    const cleanup = () => input.remove();
    input.addEventListener("change", () => {
      const file = input.files?.[0];
      if (!file) {
        cleanup();
        resolve(null);
        return;
      }
      if (file.size > MAX_TEXT_BYTES) {
        cleanup();
        reject(new Error(`That file is larger than ${MAX_TEXT_BYTES / 1_000_000} MB.`));
        return;
      }
      file
        .text()
        .then((text) => {
          cleanup();
          resolve({ name: file.name, text });
        })
        .catch((error: unknown) => {
          cleanup();
          reject(error instanceof Error ? error : new Error("Could not read that file."));
        });
    });
    // A cancelled picker fires no change event, so nothing resolves; the caller
    // simply gets no result and the dialog stays inert.
    document.body.appendChild(input);
    input.click();
  });
}
