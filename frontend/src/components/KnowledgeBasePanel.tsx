import { useEffect, useState } from "react";
import {
  addBaseMember, archiveKnowledgeBase, createKnowledgeBase, getKnowledgeScope, listAttachments,
  listBaseMembers, listDocuments, listKnowledgeBases, removeBaseMember, renameKnowledgeBase, setAttachments,
} from "../api/knowledge";
import type { DocumentRecord, KnowledgeBase, ScopeDocument } from "../api/knowledge";
import { listThreads } from "../api/runtime";
import type { ThreadDto } from "../api/runtime";

export default function KnowledgeBasePanel({ threadId }: { threadId: string }) {
  const [bases, setBases] = useState<KnowledgeBase[]>([]);
  const [attached, setAttached] = useState<string[]>([]);
  const [scope, setScope] = useState<ScopeDocument[]>([]);
  const [threads, setThreads] = useState<ThreadDto[]>([]);
  const [source, setSource] = useState(threadId);
  const [documents, setDocuments] = useState<DocumentRecord[]>([]);
  const [members, setMembers] = useState<ScopeDocument[]>([]);
  const [baseId, setBaseId] = useState("");
  const [name, setName] = useState("");
  const [docId, setDocId] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const visible = bases.filter((base) => !base.archived_at);

  useEffect(() => {
    let live = true;
    Promise.all([listKnowledgeBases(), listAttachments(threadId), getKnowledgeScope(threadId), listThreads()])
      .then(([all, links, documents, choices]) => {
        if (!live) return;
        setBases(all);
        setAttached(links.map((item) => item.id));
        setScope(documents);
        setThreads(choices);
        setBaseId((selected) =>
          all.some((base) => base.id === selected && !base.archived_at)
            ? selected
            : all.find((base) => !base.archived_at)?.id ?? ""
        );
      })
      .catch((reason) => { if (live) setError(String(reason)); });
    return () => { live = false; };
  }, [threadId, revision]);

  useEffect(() => {
    let live = true;
    setDocuments([]);
    setMembers([]);
    listDocuments(source).then((rows) => {
      if (live) setDocuments(rows.filter((row) => row.active_version_id));
    }).catch((reason) => { if (live) setError(String(reason)); });
    if (baseId) {
      listBaseMembers(baseId).then((rows) => {
        if (live) setMembers(rows);
      }).catch((reason) => { if (live) setError(String(reason)); });
    }
    return () => { live = false; };
  }, [source, baseId, revision]);

  async function update(action: () => Promise<unknown>) {
    setPending(true);
    setError("");
    try {
      await action();
      setRevision((old) => old + 1);
    } catch (reason) {
      setError(String(reason));
    } finally {
      setPending(false);
    }
  }

  return (
    <section aria-label="持久知识库">
      <h3>持久知识库</h3>
      <p>关联后可在当前会话检索库成员。源会话重建或移除索引会影响关联库，历史引用仍可查看。</p>
      <button onClick={() => setRevision((old) => old + 1)}>刷新知识库</button>
      {error && <output role="alert">{error}</output>}
      <label>
        知识库名称
        <input value={name} maxLength={100} onChange={(event) => setName(event.target.value)} />
      </label>
      <button disabled={pending || !name.trim()} onClick={() => update(() => createKnowledgeBase(name.trim()))}>
        新建知识库
      </button>
      {visible.length > 0 && (
        <>
          <label>
            管理知识库
            <select value={baseId} onChange={(event) => setBaseId(event.target.value)}>
              {visible.map((base) => <option key={base.id} value={base.id}>{base.name}</option>)}
            </select>
          </label>
          <button disabled={pending || !baseId || !name.trim()} onClick={() => update(() => renameKnowledgeBase(baseId, name.trim()))}>
            重命名知识库
          </button>
          <button disabled={pending || !baseId} onClick={() => {
            if (window.confirm("归档会撤回所有会话关联。原件和历史引用仍可查看。")) {
              void update(() => archiveKnowledgeBase(baseId));
            }
          }}>归档知识库</button>
          <fieldset disabled={pending}>
            <legend>当前会话关联</legend>
            {visible.map((base) => (
              <label key={base.id}>
                <input type="checkbox" checked={attached.includes(base.id)}
                  onChange={(event) => {
                    const ids = event.target.checked
                      ? [...attached, base.id]
                      : attached.filter((id) => id !== base.id);
                    void update(() => setAttachments(threadId, ids));
                  }} />
                {base.name}
              </label>
            ))}
          </fieldset>
          <label>
            文档源会话
            <select value={source} onChange={(event) => { setSource(event.target.value); setDocId(""); }}>
              {threads.map((thread) => <option key={thread.id} value={thread.id}>{thread.title}</option>)}
            </select>
          </label>
          <label>
            已索引文档
            <select value={docId} onChange={(event) => setDocId(event.target.value)}>
              <option value="">选择文档</option>
              {documents.map((doc) => <option key={doc.id} value={doc.id}>{doc.filename}</option>)}
            </select>
          </label>
          <button disabled={pending || !baseId || !docId} onClick={() => update(() => addBaseMember(baseId, docId, source))}>
            加入知识库
          </button>
          <ul>
            {members.map((doc) => (
              <li key={doc.document_id}>
                {doc.filename} · {doc.active_version_id ? "可检索" : "索引不可用"}
                <button disabled={pending} onClick={() => update(() => removeBaseMember(baseId, doc.document_id))}>
                  移除成员
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
      <h4>当前检索范围</h4>
      <ul>
        {scope.map((doc) => (
          <li key={doc.document_id}>
            {doc.filename} · {doc.base_name ?? "本会话"} · {doc.active_version_id ? "已索引" : "索引不可用"}
          </li>
        ))}
      </ul>
    </section>
  );
}
