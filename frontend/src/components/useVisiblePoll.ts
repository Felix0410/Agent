import { useEffect } from "react";

/** 同一面板在可见时串行轮询，隐藏或离开立即取消。 */
export default function useVisiblePoll(
  active: boolean,
  milliseconds: number,
  refresh: (signal: AbortSignal) => Promise<void>,
) {
  useEffect(() => {
    if (!active) return;
    let live = true;
    let controller: AbortController | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    function tick() {
      if (document.hidden || controller || !live) return;
      const attempt = new AbortController();
      controller = attempt;
      void refresh(attempt.signal).finally(() => {
        if (controller !== attempt) return;
        controller = null;
        if (live && !document.hidden) timer = setTimeout(tick, milliseconds);
      });
    }
    function visible() {
      clearTimeout(timer);
      if (document.hidden) {
        controller?.abort();
        controller = null;
      } else {
        tick();
      }
    }
    document.addEventListener("visibilitychange", visible);
    tick();
    return () => {
      live = false;
      controller?.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [active, milliseconds, refresh]);
}
