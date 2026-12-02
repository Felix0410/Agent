import { useEffect, useState } from "react";
import { decideApproval, getApproval, type ApprovalDecision, type ApprovalDto } from "../api/runtime";

import { readPlanner, type Plan } from "../api/planner";
import { PlanChanges } from "./PlanningPanel";

export default function ApprovalPanel({
  runId,
  phase,
}: {
  runId: string;
  phase: "WAITING_APPROVAL" | "RESUME_QUEUED";
}) {
  const [approval, setApproval] = useState<ApprovalDto | null>(null);
  const [decisions, setDecisions] = useState<(ApprovalDecision | null)[]>([]);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [notice, setNotice] = useState("");
  const [reviewedPlans, setReviewedPlans] = useState<Record<string, boolean>>({});

  useEffect(() => {
    let live = true;
    // 刷新后从服务器获取审查内容和已保存决定，未选择的动作保持待审核。
    getApproval(runId)
      .then((data) => {
        if (!live || !data) return;
        setApproval(data);
        setDecisions(data.actions.map((_, i) => {
          const previous = data.decision?.[i];
          if (!previous) return null;
          if (previous.type === "edit") {
            return { type: "edit", args: previous.edited_action!.args };
          }
          return { type: previous.type, ...(previous.message ? { reason: previous.message } : {}) };
        }));
      })
      .catch((error) => {
        if (live) setNotice(String(error));
      });
    return () => { live = false; };
  }, [runId, phase]);

  useEffect(() => {
    setReviewedPlans({});
  }, [approval?.id, approval?.revision]);

  const decisionIncomplete = decisions.some((decision, index) => {
    if (!decision) return true;
    const action = approval?.actions[index];
    return action?.name === "apply_plan_draft" && decision.type === "approve" && !reviewedPlans[action.tool_call_id];
  });

  function select(index: number, decision: ApprovalDecision) {
    setDecisions((old) => old.map((value, i) => i === index ? decision : value));
  }

  async function submit() {
    if (!approval || busy || decisionIncomplete) return;
    setBusy(true);
    setNotice("");
    try {
      await decideApproval(runId, approval.id, approval.revision, decisions as ApprovalDecision[]);
      setSent(true);
      setNotice("决定已保存，正在等待原 Run 恢复。");
    } catch (error) {
      setNotice(String(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="approval-card" aria-label="工具审批">
      <h3>{phase === "WAITING_APPROVAL" ? "等待审批" : "等待恢复"}</h3>
      {approval?.actions.map((action, i) => {
        const choice = decisions[i];
        const locked = busy || sent || phase === "RESUME_QUEUED";
        const schedule = ["create_schedule", "update_schedule", "cancel_schedule"].includes(action.name);
        return (
          <fieldset key={action.tool_call_id} disabled={locked}>
            <legend>{action.name}</legend>
            {schedule && <p>请核对绝对日期、时区、事件 ID 和版本。若需改动，请拒绝后重新提出。</p>}
            <details open>
              <summary>查看完整参数</summary>
              <pre>{JSON.stringify(action.args, null, 2)}</pre>
            </details>
            {action.name === "apply_plan_draft" && (
              <PlanReview
                id={String(action.args.draft_id ?? "")}
                revision={Number((action.args.changes as { expected_revision?: number } | undefined)?.expected_revision)}
                onReviewed={(ready) => setReviewedPlans((old) => ({ ...old, [action.tool_call_id]: ready }))}
              />
            )}
            <label>
              审批决定
              <select
                value={choice?.type ?? ""}
                onChange={(event) => {
                  const type = event.target.value as ApprovalDecision["type"];
                  if (type === "edit") {
                    select(i, { type, args: {
                      filename: String(action.args.filename ?? ""),
                      content: String(action.args.content ?? ""),
                    } });
                  } else {
                    select(i, { type });
                  }
                }}
              >
                <option value="" disabled>请选择</option>
                {action.allowed_decisions.map((type) => (
                  <option key={type} value={type}>
                    {{ approve: "批准", edit: "编辑后批准", reject: "拒绝" }[type]}
                  </option>
                ))}
              </select>
            </label>
            {choice?.type === "edit" && (
              <>
                <label>
                  文件名
                  <input value={choice.args.filename} onChange={(event) => {
                    select(i, { ...choice, args: { ...choice.args, filename: event.target.value } });
                  }} />
                </label>
                <label>
                  文件正文
                  <textarea value={choice.args.content} onChange={(event) => {
                    select(i, { ...choice, args: { ...choice.args, content: event.target.value } });
                  }} />
                </label>
              </>
            )}
            {choice?.type === "reject" && (
              <label>
                拒绝原因（可选）
                <input maxLength={300} value={choice.reason ?? ""} onChange={(event) => {
                  select(i, { type: "reject", reason: event.target.value });
                }} />
              </label>
            )}
          </fieldset>
        );
      })}
      {approval && (
        <button className="primary-button" disabled={busy || sent || decisionIncomplete} onClick={() => void submit()}>
          {phase === "WAITING_APPROVAL" ? "提交审批" : "用已保存的决定尝试恢复"}
        </button>
      )}
      {notice && <p role="status">{notice}</p>}
    </section>
  );
}


function PlanReview({ id, revision, onReviewed }: {
  id: string; revision: number; onReviewed: (ready: boolean) => void;
}) {
  const [draft, setDraft] = useState<Plan | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setDraft(null);
    setError("");
    readPlanner<Plan>(`/plans/${encodeURIComponent(id)}`, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setDraft(result);
      })
      .catch((error) => {
        if (!controller.signal.aborted) setError((error as Error).message);
      });
    return () => controller.abort();
  }, [id, revision]);
  if (error) return <p role="alert">{error}</p>;
  if (!draft) return <p>正在读取所提议的计划版本…</p>;
  if (draft.status !== "DRAFT" || draft.revision !== revision) return <p>草稿已变化，请拒绝后重新生成。</p>;
  return (
    <>
      {draft.reason && <p>{draft.reason}</p>}
      <PlanChanges changes={draft.operations.diff} timezone={draft.timezone} />
      <label><input type="checkbox" onChange={(event) => onReviewed(event.target.checked)} /> 已核对全部日程变化</label>
    </>
  );
}
