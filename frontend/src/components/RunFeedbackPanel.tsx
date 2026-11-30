import { useEffect, useState } from "react";
import { getFeedback, sendFeedback, withdrawFeedback } from "../api/memory";
import type { RunFeedback } from "../api/memory";

export default function RunFeedbackPanel({ runId, succeeded }: { runId: string; succeeded: boolean }) {
  const [feedback, setFeedback] = useState<RunFeedback | null>(null);
  const [comment, setComment] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    getFeedback(runId).then((result) => {
      if (active && result) {
        setFeedback(result);
        setComment(result.comment ?? "");
        setConfirmed(Boolean(result.confirmed));
      }
    }).catch((reason) => { if (active) setError(String(reason)); });
    return () => { active = false; };
  }, [runId]);

  async function save(rating: RunFeedback["rating"]) {
    setSaving(true);
    setError("");
    try {
      const result = await sendFeedback(runId, {
        rating, comment: comment.trim() || null,
        confirmed: succeeded && rating === "POSITIVE" && confirmed,
      });
      setFeedback(result);
      setConfirmed(Boolean(result.confirmed));
      window.dispatchEvent(new Event("memory-feedback-changed"));
    } catch (reason) {
      setError(String(reason));
    } finally {
      setSaving(false);
    }
  }

  async function withdraw() {
    setSaving(true);
    setError("");
    try {
      await withdrawFeedback(runId);
      setFeedback(null);
      setComment("");
      setConfirmed(false);
      window.dispatchEvent(new Event("memory-feedback-changed"));
    } catch (reason) {
      setError(String(reason));
    } finally {
      setSaving(false);
    }
  }

  return (
    <details className="run-feedback">
      <summary>任务反馈{feedback && ` · 第 ${feedback.revision} 版`}</summary>
      <label>
        反馈（可选，请勿填写隐私或凭据）
        <textarea value={comment} maxLength={480} onChange={(event) => setComment(event.target.value)} />
      </label>
      {succeeded && (
        <label>
          <input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />
          确认结果有效，启用经验学习时提炼经验
        </label>
      )}
      <button disabled={saving} onClick={() => save("POSITIVE")}>有帮助</button>
      <button disabled={saving} onClick={() => save("NEGATIVE")}>需改进</button>
      <p>可说明实际遗漏和如何核验。启用失败教训学习后，具体负反馈须经审核才可供后续任务参考。</p>
      {feedback && (
        <button disabled={saving} onClick={() => {
          if (window.confirm("撤回此反馈及其派生记忆的来源？")) void withdraw();
        }}>撤回反馈</button>
      )}
      {feedback && <output>已记录{feedback.rating === "POSITIVE" ? "正向" : "负向"}反馈。</output>}
      {error && <output role="alert">{error}</output>}
    </details>
  );
}
