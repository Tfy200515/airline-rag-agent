"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowRightLeft, Database, Plus, Trash2, Upload } from "lucide-react";

import { Button } from "@/components/ui/button";
import { deleteFile, uploadFile } from "@/lib/file-api";
import {
  createKnowledgeBase,
  deleteKnowledgeBase,
  listKnowledgeBaseFiles,
  listKnowledgeBases,
  moveFilesIntoKnowledgeBase,
  type KnowledgeBase,
  type KnowledgeBaseFile,
} from "@/lib/knowledge-base-api";

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export default function KnowledgeBasePage() {
  const [bases, setBases] = useState<KnowledgeBase[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [files, setFiles] = useState<KnowledgeBaseFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [filesLoading, setFilesLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  const loadBases = useCallback(async () => {
    try {
      setError(null);
      const list = await listKnowledgeBases();
      setBases(list);
      setSelectedId((current) => {
        if (current && list.some((base) => base.id === current)) return current;
        return list[0]?.id ?? null;
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : "加载知识库失败");
    } finally {
      setLoading(false);
    }
  }, []);

  const loadFiles = useCallback(async (id: string) => {
    setFilesLoading(true);
    try {
      setError(null);
      setFiles(await listKnowledgeBaseFiles(id));
    } catch (e) {
      setError(e instanceof Error ? e.message : "加载文件失败");
    } finally {
      setFilesLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadBases();
  }, [loadBases]);

  useEffect(() => {
    if (selectedId) {
      void loadFiles(selectedId);
    } else {
      setFiles([]);
    }
  }, [selectedId, loadFiles]);

  async function handleCreate() {
    const name = newName.trim();
    if (!name) return;
    setBusy(true);
    setError(null);
    try {
      const created = await createKnowledgeBase({ name });
      setNewName("");
      setSelectedId(created.id);
      await loadBases();
    } catch (e) {
      setError(e instanceof Error ? e.message : "创建失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteBase(base: KnowledgeBase) {
    if (
      !window.confirm(
        `确定删除知识库「${base.name}」？其中的 ${base.file_count} 个文件会退回默认知识库，不会被删除。`,
      )
    ) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await deleteKnowledgeBase(base.id);
      setSelectedId(null);
      await loadBases();
    } catch (e) {
      setError(e instanceof Error ? e.message : "删除失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleUpload(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file || !selectedId) return;
    setBusy(true);
    setError(null);
    try {
      await uploadFile(file, selectedId);
      await Promise.all([loadFiles(selectedId), loadBases()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "上传失败");
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  async function handleDeleteFile(file: KnowledgeBaseFile) {
    if (
      !window.confirm(
        `确定删除「${file.filename}」？该文件的分块向量会一并删除，检索将不再命中。`,
      )
    ) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await deleteFile(file.id);
      if (selectedId) await Promise.all([loadFiles(selectedId), loadBases()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "删除失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleMoveFile(file: KnowledgeBaseFile, targetId: string) {
    if (!targetId || targetId === selectedId) return;
    const target = bases.find((base) => base.id === targetId);
    if (!target) return;
    setBusy(true);
    setError(null);
    try {
      await moveFilesIntoKnowledgeBase(targetId, [file.id]);
      if (selectedId) await Promise.all([loadFiles(selectedId), loadBases()]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "移动失败");
    } finally {
      setBusy(false);
    }
  }

  const selected = bases.find((base) => base.id === selectedId) ?? null;

  return (
    <div className="mx-auto w-full max-w-5xl space-y-6 p-4 sm:p-6">
      <header>
        <h1 className="text-foreground text-xl font-semibold">知识库</h1>
        <p className="text-foreground/60 mt-1 text-sm">
          文件按知识库分组，对话时只会检索你选中的库。上传的文档会被切分并向量化。
        </p>
      </header>

      {error && (
        <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-600">
          {error}
        </div>
      )}

      <div className="grid gap-4 md:grid-cols-[260px_1fr]">
        <aside className="border-border bg-card rounded-xl border">
          <div className="border-border flex items-center gap-2 border-b p-3">
            <input
              value={newName}
              onChange={(event) => setNewName(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") void handleCreate();
              }}
              placeholder="新建知识库…"
              className="border-border bg-background focus:border-foreground/30 min-w-0 flex-1 rounded-lg border px-2 py-1.5 text-sm outline-none"
            />
            <Button
              size="icon"
              variant="ghost"
              disabled={busy || !newName.trim()}
              onClick={() => void handleCreate()}
              aria-label="新建知识库"
            >
              <Plus className="h-4 w-4" />
            </Button>
          </div>

          {loading ? (
            <p className="text-foreground/50 p-4 text-sm">加载中…</p>
          ) : (
            <ul className="divide-border divide-y">
              {bases.map((base) => (
                <li key={base.id}>
                  <div
                    className={`flex items-center gap-2 px-3 py-2.5 ${
                      base.id === selectedId ? "bg-foreground/[0.06]" : ""
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => setSelectedId(base.id)}
                      className="min-w-0 flex-1 text-left"
                    >
                      <p className="text-foreground flex items-center gap-1.5 truncate text-sm font-medium">
                        {base.name}
                        {base.is_default && (
                          <span className="border-border text-foreground/50 rounded border px-1 text-[10px]">
                            默认
                          </span>
                        )}
                      </p>
                      <p className="text-foreground/50 mt-0.5 text-xs">
                        {base.file_count} 个文件 · {base.chunk_count} 个分块
                      </p>
                    </button>
                    {!base.is_default && (
                      <Button
                        variant="ghost"
                        size="icon"
                        disabled={busy}
                        onClick={() => void handleDeleteBase(base)}
                        aria-label="删除知识库"
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </aside>

        <section className="border-border bg-card rounded-xl border">
          <div className="border-border flex flex-wrap items-center justify-between gap-3 border-b p-3">
            <div className="min-w-0">
              <p className="text-foreground truncate text-sm font-medium">
                {selected ? selected.name : "未选择知识库"}
              </p>
              <p className="text-foreground/50 mt-0.5 text-xs">
                {selected?.description ?? "上传的文件会进入当前选中的知识库"}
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
                disabled={busy || !selectedId}
                className="gap-1.5"
              >
                <Upload className="h-4 w-4" />
                {busy ? "处理中…" : "上传到本库"}
              </Button>
            </div>
          </div>

          {filesLoading ? (
            <p className="text-foreground/50 p-6 text-sm">加载中…</p>
          ) : files.length === 0 ? (
            <div className="flex flex-col items-center gap-2 p-10 text-center">
              <Database className="text-foreground/30 h-8 w-8" />
              <p className="text-foreground/60 text-sm">这个知识库还没有文件</p>
              <p className="text-foreground/40 text-xs">
                上传后这里会显示文件名、大小和已生成的分块数量
              </p>
            </div>
          ) : (
            <ul className="divide-border divide-y">
              {files.map((file) => (
                <li key={file.id} className="flex items-center gap-3 px-4 py-3">
                  <div className="min-w-0 flex-1">
                    <p className="text-foreground truncate text-sm font-medium">
                      {file.filename}
                    </p>
                    <p className="text-foreground/50 mt-0.5 text-xs">
                      {formatSize(file.size)} ·{" "}
                      <span
                        className={
                          file.chunk_count > 0 ? "text-green-600" : "text-amber-600"
                        }
                      >
                        {file.chunk_count} 个分块
                      </span>
                    </p>
                  </div>
                  {bases.length > 1 && (
                    <select
                      className="border-border bg-background text-foreground/70 h-8 rounded-md border px-2 text-xs"
                      value=""
                      disabled={busy}
                      onChange={(event) => void handleMoveFile(file, event.target.value)}
                      aria-label="移动到其他知识库"
                    >
                      <option value="">移到…</option>
                      {bases
                        .filter((base) => base.id !== selectedId)
                        .map((base) => (
                          <option key={base.id} value={base.id}>
                            {base.name}
                          </option>
                        ))}
                    </select>
                  )}
                  <Button
                    variant="ghost"
                    size="icon"
                    disabled={busy}
                    onClick={() => void handleDeleteFile(file)}
                    aria-label="删除文件"
                  >
                    <Trash2 className="h-4 w-4" />
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      <p className="text-foreground/40 text-xs">
        分块数量为 0 表示该文件没有可解析的文本（图片、扫描件等），不会被检索到。
        删除知识库时，里面的文件会退回默认知识库。
      </p>
    </div>
  );
}
