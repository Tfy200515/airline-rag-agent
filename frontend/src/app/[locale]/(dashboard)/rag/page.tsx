"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Database, Trash2, Upload } from "lucide-react";

import { Button } from "@/components/ui/button";
import { deleteFile, listFiles, uploadFile, type FileListItem } from "@/lib/file-api";

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export default function KnowledgeBasePage() {
  const [files, setFiles] = useState<FileListItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const refresh = useCallback(async () => {
    try {
      setError(null);
      setFiles(await listFiles());
    } catch (e) {
      setError(e instanceof Error ? e.message : "加载失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function handleUpload(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      await uploadFile(file);
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "上传失败");
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  async function handleDelete(id: string, filename: string) {
    if (!window.confirm(`确定删除「${filename}」？该文件的分块向量会一并删除，检索将不再命中。`)) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await deleteFile(id);
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "删除失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto w-full max-w-4xl space-y-6 p-4 sm:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-foreground text-xl font-semibold">知识库</h1>
          <p className="text-foreground/60 mt-1 text-sm">
            上传的文档会被切分并向量化，对话时按语义检索引用。
          </p>
        </div>
        <div>
          <input
            ref={inputRef}
            type="file"
            className="hidden"
            accept=".txt,.md,.csv,.json,.pdf,.docx,.html,.yaml,.yml"
            onChange={handleUpload}
          />
          <Button
            onClick={() => inputRef.current?.click()}
            disabled={busy}
            className="gap-1.5"
          >
            <Upload className="h-4 w-4" />
            {busy ? "处理中…" : "上传文档"}
          </Button>
        </div>
      </header>

      {error && (
        <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-600">
          {error}
        </div>
      )}

      <div className="border-border bg-card rounded-xl border">
        {loading ? (
          <p className="text-foreground/50 p-6 text-sm">加载中…</p>
        ) : files.length === 0 ? (
          <div className="flex flex-col items-center gap-2 p-10 text-center">
            <Database className="text-foreground/30 h-8 w-8" />
            <p className="text-foreground/60 text-sm">还没有上传任何文档</p>
            <p className="text-foreground/40 text-xs">
              上传后这里会显示文件名、大小和已生成的分块数量
            </p>
          </div>
        ) : (
          <ul className="divide-border divide-y">
            {files.map((file) => (
              <li key={file.id} className="flex items-center gap-3 px-4 py-3">
                <div className="min-w-0 flex-1">
                  <p className="text-foreground truncate text-sm font-medium">{file.filename}</p>
                  <p className="text-foreground/50 mt-0.5 text-xs">
                    {formatSize(file.size)} · {file.file_type} ·{" "}
                    <span className={file.chunk_count > 0 ? "text-green-600" : "text-amber-600"}>
                      {file.chunk_count} 个分块
                    </span>
                  </p>
                </div>
                <Button
                  variant="ghost"
                  size="icon"
                  disabled={busy}
                  onClick={() => handleDelete(file.id, file.filename)}
                  aria-label="删除"
                >
                  <Trash2 className="h-4 w-4" />
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <p className="text-foreground/40 text-xs">
        分块数量为 0 表示该文件没有可解析的文本（图片、扫描件等），不会被检索到。
      </p>
    </div>
  );
}
