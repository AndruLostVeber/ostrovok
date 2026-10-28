import type { KeyboardEvent, PointerEvent } from "react";

// насколько дальше минимума надо утянуть край, чтобы панель закрылась
const CLOSE_PAST = 72;

type Props = {
  /** left — край левого меню (тянем вправо — шире), right — край правой панели (тянем влево — шире) */
  edge: "left" | "right";
  cssVar: string; closingClass: string; label: string;
  width: number; min: number; max: () => number; fallback: number;
  onWidth: (w: number) => void; onClose: () => void;
};

const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), Math.max(lo, hi));

/** Ручка между панелью и чатом. Ширина меняется только в пределах, где вёрстка не ломается:
 * текст не сжимается в узкий столбик. Утянули за минимум — панель тускнеет и закрывается целиком при отпускании. */
export function Resizer({ edge, cssVar, closingClass, label, width, min, max, fallback, onWidth, onClose }: Props) {
  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const handle = e.currentTarget;
    const app = handle.closest<HTMLElement>(".app");
    if (!app) return;
    handle.setPointerCapture(e.pointerId);
    const startX = e.clientX;
    let current = width;
    let closing = false;
    document.documentElement.classList.add("is-resizing");

    // во время перетаскивания пишем ширину прямо в CSS-переменную: чат с сообщениями не перерисовывается
    const move = (ev: globalThis.PointerEvent) => {
      const raw = width + (edge === "left" ? ev.clientX - startX : startX - ev.clientX);
      closing = raw < min - CLOSE_PAST;
      app.classList.toggle(closingClass, closing);
      current = clamp(raw, min, max());
      app.style.setProperty(cssVar, `${current}px`);
    };
    const up = () => {
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", up);
      handle.removeEventListener("pointercancel", up);
      document.documentElement.classList.remove("is-resizing");
      app.classList.remove(closingClass);
      if (closing) {
        // закрытая панель откроется с прежней шириной, а не с минимальной
        app.style.setProperty(cssVar, `${width}px`);
        onClose();
      } else onWidth(current);
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", up);
    handle.addEventListener("pointercancel", up);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const step = (e.shiftKey ? 48 : 16) * ((e.key === "ArrowRight") === (edge === "left") ? 1 : -1);
    onWidth(clamp(width + step, min, max()));
  };

  return (
    <div className={`resizer resizer--${edge}`} role="separator" aria-orientation="vertical" aria-label={label}
      aria-valuenow={width} aria-valuemin={min} aria-valuemax={Math.round(max())} tabIndex={0}
      title="Потяните, чтобы изменить ширину. Двойной клик — исходная ширина"
      onPointerDown={onPointerDown} onKeyDown={onKeyDown} onDoubleClick={() => onWidth(fallback)} />
  );
}
