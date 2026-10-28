import { type CSSProperties, useEffect, useRef, useState } from "react";
import { Chat } from "./components/chat/Chat";
import { PlanPanel } from "./components/plan/PlanPanel";
import { Resizer } from "./components/shell/Resizer";
import { Sidebar } from "./components/shell/Sidebar";
import { usePrefs } from "./hooks/usePrefs";
import { type PendingKind, useTrip } from "./hooks/useTrip";

// с этой ширины панель поездки — выезжающая шторка, а меню — шторка с другой стороны
const NARROW_PANEL = "(max-width: 1099px)";
const NARROW_MENU = "(max-width: 767px)";
const narrow = (query: string) => window.matchMedia(query).matches;

// пределы ширины, в которых содержимое панелей не ломается; чату оставляем не меньше CHAT_MIN
const SIDE = { min: 220, max: 420, fallback: 272 };
const PANEL = { min: 320, max: 560, fallback: 380 };
const CHAT_MIN = 480;
const GUTTERS = 24;
const LAYOUT_KEY = "odin.layout";

type Widths = { side: number; panel: number };

function readWidths(): Widths {
  try {
    const saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) ?? "{}");
    const pick = (v: unknown, lim: typeof SIDE) => (typeof v === "number" && v >= lim.min && v <= lim.max ? v : lim.fallback);
    return { side: pick(saved.side, SIDE), panel: pick(saved.panel, PANEL) };
  } catch {
    return { side: SIDE.fallback, panel: PANEL.fallback };
  }
}

export function App() {
  const [prefs, setPrefs] = usePrefs();
  const t = useTrip(prefs.name);
  // меню и панель поездки при открытии скрыты — открываются кнопками в шапке чата
  const [menuOpen, setMenuOpen] = useState(false);
  const [panelOpen, setPanelOpen] = useState(false);
  const [widths, setWidths] = useState<Widths>(readWidths);
  const lastKind = useRef<PendingKind | null>(null);
  const hasInfo = t.messages.some((m) => m.role === "user");
  const badge = t.order ? "✓" : t.cart?.bundle ? "1" : null;

  useEffect(() => {
    if (t.pending) lastKind.current = t.pending;
  }, [t.pending]);

  // выбор пакета и оплата — явные действия, после них показываем корзину; при загрузке поездки панель не открываем
  useEffect(() => {
    if ((lastKind.current === "select_bundle" && t.cart?.bundle) || (lastKind.current === "pay" && t.order)) setPanelOpen(true);
  }, [t.cart?.bundle?.bundle_id, t.order?.order_id]);

  const setWidth = (key: keyof Widths, value: number) => {
    setWidths((w) => {
      const next = { ...w, [key]: Math.round(value) };
      try {
        localStorage.setItem(LAYOUT_KEY, JSON.stringify(next));
      } catch {
        /* приватный режим — ширина живёт до перезагрузки */
      }
      return next;
    });
  };
  const sideMax = () => Math.min(SIDE.max, innerWidth - CHAT_MIN - GUTTERS - (panelOpen ? widths.panel + GUTTERS : 0));
  const panelMax = () => Math.min(PANEL.max, innerWidth - CHAT_MIN - GUTTERS - (menuOpen ? widths.side + GUTTERS : 0));
  const style = { "--side-w": `${widths.side}px`, "--panel-w": `${widths.panel}px` } as CSSProperties;

  // клик по закреплённому условию: открываем панель и «Изменить условия», фокус — на нужное поле
  const openField = (field: string) => {
    setPanelOpen(true);
    window.setTimeout(() => {
      const target = document.querySelector<HTMLElement>(`[data-plan-field="${field}"]`);
      const details = target?.closest("details");
      if (details) details.open = true;
      target?.scrollIntoView({ behavior: "smooth", block: "center" });
      const control = target?.querySelector<HTMLElement>("input,select,button");
      (control ?? target)?.focus({ preventScroll: true });
    }, 280);
  };

  return (
    <div className={`app${menuOpen ? " app--menu" : ""}${panelOpen ? " app--panel" : ""}`} style={style}>
      <Sidebar t={t} prefs={prefs} setPrefs={setPrefs}
        onClose={() => setMenuOpen(false)} onPicked={() => narrow(NARROW_MENU) && setMenuOpen(false)} />
      <Resizer edge="left" cssVar="--side-w" closingClass="app--side-closing" label="Ширина меню"
        width={widths.side} min={SIDE.min} max={sideMax} fallback={SIDE.fallback}
        onWidth={(w) => setWidth("side", w)} onClose={() => setMenuOpen(false)} />
      <Chat t={t} menuOpen={menuOpen} panelOpen={panelOpen} badge={badge} dot={hasInfo && !panelOpen}
        onOpenMenu={() => setMenuOpen(true)} onTogglePanel={() => setPanelOpen((v) => !v)} onOpenCart={() => setPanelOpen(true)}
        onField={openField} />
      <Resizer edge="right" cssVar="--panel-w" closingClass="app--panel-closing" label="Ширина панели поездки"
        width={widths.panel} min={PANEL.min} max={panelMax} fallback={PANEL.fallback}
        onWidth={(w) => setWidth("panel", w)} onClose={() => setPanelOpen(false)} />
      <div className="plan-wrap">
        <div className="plan-backdrop" onClick={() => setPanelOpen(false)} aria-hidden />
        <PlanPanel t={t} prefs={prefs} onClose={() => setPanelOpen(false)}
          onApplied={() => narrow(NARROW_PANEL) && setPanelOpen(false)} />
      </div>
    </div>
  );
}
