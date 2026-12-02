import { useCallback, useEffect, useState } from "react";
import {
  decideCandidate, decideLesson, deleteLessonDraft, listExperiences, listFailureLessons,
  listLearnedSkills, listSkillCandidates, manageSkill,
} from "../api/memory";
import type { FailureLesson, LearnedSkill, MemoryEntry, SkillCandidate } from "../api/memory";

import useVisiblePoll from "./useVisiblePoll";

export default function ExperiencePanel({
  epoch,
  enabled,
  lessonsEnabled,
}: {
  epoch: number;
  enabled: boolean;
  lessonsEnabled: boolean;
}) {
  const [experiences, setExperiences] = useState<MemoryEntry[]>([]);
  const [candidates, setCandidates] = useState<SkillCandidate[]>([]);
  const [lessons, setLessons] = useState<FailureLesson[]>([]);
  const [skills, setSkills] = useState<LearnedSkill[]>([]);
  const [error, setError] = useState("");

  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      const [learned, drafts, published, lessonDrafts] = await Promise.all([
        listExperiences(signal), listSkillCandidates(signal), listLearnedSkills(signal), listFailureLessons(signal),
      ]);
      if (signal?.aborted) return;
      setExperiences(learned);
      setCandidates(drafts);
      setSkills(published);
      setLessons(lessonDrafts);
      setError("");
    } catch (reason) {
      if (!signal?.aborted) setError(String(reason));
    }
  }, [epoch]);
  useVisiblePoll(true, 4000, refresh);

  useEffect(() => {
    const sync = () => { void refresh(); };
    window.addEventListener("memory-feedback-changed", sync);
    return () => window.removeEventListener("memory-feedback-changed", sync);
  }, [refresh]);

  async function update(action: () => Promise<void>) {
    try {
      await action();
      await refresh();
    } catch (reason) {
      setError(String(reason));
    }
  }

  return (
    <section aria-label="任务经验和已学习技能">
      <h3>任务经验和已学习技能</h3>
      <p>{enabled ? "经验学习已启用，批准后发布 Skill。" : "经验学习已停用。"}</p>
      {enabled && <p>提炼使用工具名称、核验类型和可选反馈，发送至配置的 ChatModel。</p>}
      {error && <output role="alert">{error}</output>}
      {experiences.map((item) => (
        <p key={item.id}>{item.subject} · {item.scope_key} · {item.sources.length} 个已记录来源</p>
      ))}
      {candidates.map((item) => (
        <details key={item.id}>
          <summary>{item.name} · {item.state}{item.target_version && " · 修订"}</summary>
          <p>来源 Run {item.run_id} · 反馈第 {item.feedback_revision} 版</p>
          {item.comment && <p>{item.comment}</p>}
          {item.draft && (
            <>
              <p>{item.draft.title} · {item.draft.when_to_use}</p>
              <p>前置工具 {item.draft.required_tools.join("、")}</p>
              <ol>{item.draft.steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
              <p>核验 {item.draft.verification}</p>
              <p>失败处理 {item.draft.avoid}</p>
            </>
          )}
          {item.state === "PENDING_REVIEW" && (
            <>
              <button disabled={!enabled} onClick={() => update(() => decideCandidate(item.id, "approve"))}>批准发布</button>
              <button onClick={() => update(() => decideCandidate(item.id, "reject"))}>拒绝草稿</button>
            </>
          )}
        </details>
      ))}
      <h3>失败教训</h3>
      <p>{lessonsEnabled
        ? "具体负反馈可提炼待审教训，批准后在相关任务中提供检查建议。"
        : "失败教训学习已停用。"}
      </p>
      {lessons.map((item) => (
        <details key={item.id}>
          <summary>{item.draft?.task_type ?? "失败教训"} · {item.state}</summary>
          <p>来源 Run {item.run_id} · 反馈第 {item.feedback_revision} 版</p>
          {item.draft && (
            <dl>
              <dt>观察结果</dt><dd>{item.draft.observed_problem}</dd>
              <dt>反馈原文</dt><dd>{item.draft.source_quote}</dd>
              <dt>证据标识</dt><dd>{item.draft.observed_evidence_refs.join("、")}</dd>
              <dt>建议避免</dt><dd>{item.draft.suggested_avoidance}</dd>
              <dt>建议核验</dt><dd>{item.draft.verification}</dd>
              <dt>不确定性</dt><dd>{item.draft.uncertainty}</dd>
            </dl>
          )}
          {item.state === "PENDING_REVIEW" && (
            <>
              <button disabled={!lessonsEnabled} onClick={() => update(async () => {
                await decideLesson(item.id, "approve");
                window.dispatchEvent(new Event("memory-feedback-changed"));
              })}>批准教训</button>
              <button onClick={() => update(() => decideLesson(item.id, "reject"))}>拒绝教训</button>
            </>
          )}
          {item.draft && item.state !== "APPROVED" && (
            <button onClick={() => {
              if (window.confirm("删除此教训草稿正文？")) {
                void update(() => deleteLessonDraft(item.id));
              }
            }}>删除教训草稿</button>
          )}
        </details>
      ))}
      {skills.map((skill) => (
        <article key={skill.name}>
          <strong>{skill.name} · {skill.status}</strong>
          {skill.status !== "DELETED" && (
            <>
              <button onClick={() => update(() => manageSkill(skill, "disable"))}>禁用 Skill</button>
              <button onClick={() => {
                if (window.confirm("删除此 Skill 的已生成正文和候选草稿。")) {
                  void update(() => manageSkill(skill, "delete"));
                }
              }}>删除 Skill</button>
            </>
          )}
          {skill.versions.map((version) => (
            <div key={version.id}>
              <p>{version.id} · {version.status} · 加载 {version.uses} 次 · 确认有效 {version.confirmed_uses} 次</p>
              {(version.status === "APPROVED" || version.status === "NEEDS_REVIEW") && (!skill.active_version_id ||
                  skill.active_version_id !== version.id || skill.status !== "ACTIVE") && (
                  <button disabled={!enabled} onClick={() => update(() => manageSkill(skill, "rollback", version.id))}>
                    启用此版本
                  </button>
                )}
            </div>
          ))}
        </article>
      ))}
    </section>
  );
}
