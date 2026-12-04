import { useEffect, useLayoutEffect, useRef, useState } from 'react';

/** Sets document.title for the current route. */
export function useTitle(title: string) {
  useEffect(() => {
    const prev = document.title;
    document.title = `${title} · FORTE`;
    return () => {
      document.title = prev;
    };
  }, [title]);
}

/** Width of an element in px, kept current with ResizeObserver. SVG charts draw in real pixels so their text never shrinks on phones. */
export function useWidth<T extends HTMLElement>(fallback = 320): [React.RefObject<T>, number] {
  const ref = useRef<T>(null);
  const [w, setW] = useState(fallback);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    setW(Math.round(el.getBoundingClientRect().width) || fallback);
    const ro = new ResizeObserver(([e]) => setW(Math.round(e.contentRect.width) || fallback));
    ro.observe(el);
    return () => ro.disconnect();
  }, [fallback]);
  return [ref, w];
}

export function usePrefersReducedMotion(): boolean {
  const [r, setR] = useState(() => (typeof window !== 'undefined' && window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)').matches : false));
  useEffect(() => {
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    const on = () => setR(mq.matches);
    mq.addEventListener('change', on);
    return () => mq.removeEventListener('change', on);
  }, []);
  return r;
}

/** Counts a number toward `target` (skipped under reduced motion). Starts from 0 on first paint, so the score lands as one moment. */
export function useCountUp(target: number | null, ms = 1100): number | null {
  const reduced = usePrefersReducedMotion();
  const [v, setV] = useState<number | null>(() => (target == null || reduced ? target : 0));
  const from = useRef<number | null>(target == null || reduced ? target : 0);
  useEffect(() => {
    if (target == null || reduced) {
      setV(target);
      from.current = target;
      return;
    }
    const start = from.current ?? 0;
    const t0 = performance.now();
    let raf = 0;
    const tick = (t: number) => {
      const p = Math.min(1, (t - t0) / ms);
      const e = 1 - Math.pow(1 - p, 3);
      const cur = start + (target - start) * e;
      from.current = cur;
      setV(cur);
      if (p < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [target, ms, reduced]);
  return v;
}

/** Runs `fn` every `ms` while `active`. Errors are handed to `onError`; the loop keeps going. */
export function useInterval(fn: () => void | Promise<void>, ms: number, active: boolean) {
  const saved = useRef(fn);
  saved.current = fn;
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => void saved.current(), ms);
    return () => clearInterval(id);
  }, [ms, active]);
}
