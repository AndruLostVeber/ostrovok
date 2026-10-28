import { Minus, Plus, RefreshCw, X } from "lucide-react";
import { type ReactNode, useEffect, useMemo, useState } from "react";
import { MONTHS, ORIGINS } from "../../lib/format";
import type { TripBrief, TripType, Weights } from "../../types";

const DEFAULT_WEIGHTS: Required<Pick<Weights, "price" | "travel_time" | "location" | "meal" | "cancellation">> =
  { price: 0.35, travel_time: 0.2, location: 0.15, meal: 0.1, cancellation: 0.1 };
const WEIGHT_NAMES: Record<keyof typeof DEFAULT_WEIGHTS, string> = {
  price: "Цена", travel_time: "Время в пути", location: "Близость к пляжу", meal: "Питание", cancellation: "Гибкая отмена",
};
const TRIP_TYPES: { id: TripType; label: string }[] = [
  { id: "beach", label: "Пляж" }, { id: "city", label: "Город" }, { id: "mountains", label: "Горы" }, { id: "any", label: "Любой" },
];
const EDITABLE: (keyof TripBrief)[] = ["origin_city", "month", "date_from", "nights", "adults", "children_ages", "pets",
  "budget_rub", "trip_type", "min_sea_c", "min_air_c", "max_travel_hours", "visa_free_only", "weights", "interests", "transport",
  "excluded_destinations", "destination_scope", "visas", "transport_mode"];
// подписи пожеланий — тот же словарь, что в services/agent/agent/hints.py
const INTEREST_NAMES: Record<string, string> = {
  romantic: "Романтика", nightlife: "Ночная жизнь", diving: "Снорклинг и дайвинг", quiet: "Спокойный отдых",
  shopping: "Шопинг", food: "Гастрономия", culture: "Экскурсии", nature: "Природа", all_inclusive: "Всё включено",
  direct_flight: "Без пересадок", beachfront: "У самого моря", near_lift: "Рядом с подъёмником", flexible: "Гибкая отмена", seniors: "С пожилыми",
};

type Props = { brief: TripBrief; busy: boolean; onApply: (patch: Partial<TripBrief>) => void };

export function BriefEditor({ brief, busy, onApply }: Props) {
  const [draft, setDraft] = useState<TripBrief>(brief);
  useEffect(() => setDraft(brief), [brief]);

  const patch = useMemo(() => {
    const out: Partial<TripBrief> = {};
    for (const key of EDITABLE) {
      if (JSON.stringify(draft[key] ?? null) !== JSON.stringify(brief[key] ?? null)) {
        (out as Record<string, unknown>)[key] = draft[key];
      }
    }
    return out;
  }, [draft, brief]);
  const dirty = Object.keys(patch).length > 0;

  const set = <K extends keyof TripBrief>(key: K, value: TripBrief[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const assumed = (key: string) => brief.assumptions.includes(key);
  const weights = { ...DEFAULT_WEIGHTS, ...draft.weights };

  return (
    <form className="brief" onSubmit={(e) => { e.preventDefault(); if (dirty) onApply(patch); }}>
      <Field field="origin_city" label="Откуда" assumed={assumed("origin_city")}>
        <select disabled={draft.transport === "none"} value={draft.origin_city ?? ""} onChange={(e) => set("origin_city", e.target.value || null)}>
          <option value="">—</option>
          {ORIGINS.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
        </select>
      </Field>

      <div className="brief__row">
        <Field label="Месяц">
          <select value={draft.month ?? ""} onChange={(e) => set("month", e.target.value ? Number(e.target.value) : null)}>
            <option value="">—</option>
            {MONTHS.slice(1).map((m, i) => <option key={m} value={i + 1}>{m}</option>)}
          </select>
        </Field>
        <Field field="date_from" label="Вылет" assumed={assumed("date_from")}>
          <input type="date" value={draft.date_from ?? ""} onChange={(e) => set("date_from", e.target.value || null)} />
        </Field>
      </div>

      <div className="brief__row">
        <Field label="Ночей" assumed={assumed("nights")}>
          <Stepper value={draft.nights ?? 7} min={1} max={30} onChange={(v) => set("nights", v)} />
        </Field>
        <Field field="adults" label="Взрослых" assumed={assumed("adults")}>
          <Stepper value={draft.adults} min={1} max={8} onChange={(v) => set("adults", v)} />
        </Field>
      </div>

      <Field label="Дети">
        <div className="kids">
          {draft.children_ages.map((age, i) => (
            <span key={i} className="kid">
              <select value={age} aria-label={`Возраст ребёнка ${i + 1}`}
                onChange={(e) => set("children_ages", draft.children_ages.map((a, j) => (j === i ? Number(e.target.value) : a)))}>
                {Array.from({ length: 18 }, (_, a) => <option key={a} value={a}>{a} {a === 1 ? "год" : a < 5 && a > 0 ? "года" : "лет"}</option>)}
              </select>
              <button type="button" className="icon-btn" aria-label="Убрать ребёнка"
                onClick={() => set("children_ages", draft.children_ages.filter((_, j) => j !== i))}><X size={14} /></button>
            </span>
          ))}
          <button type="button" className="chip-btn" onClick={() => set("children_ages", [...draft.children_ages, 7])}>
            <Plus size={14} /> ребёнок
          </button>
        </div>
      </Field>

      <Field field="budget_rub" label="Бюджет на всех, ₽" assumed={assumed("budget_rub")}>
        <input type="number" inputMode="numeric" min={0} step={10000} value={draft.budget_rub ?? ""}
          placeholder="без ограничений" onChange={(e) => set("budget_rub", e.target.value ? Number(e.target.value) : null)} />
      </Field>

      <Field field="trip_type" label="Тип отдыха">
        <div className="segmented" role="radiogroup">
          {TRIP_TYPES.map((tt) => (
            <button key={tt.id} type="button" role="radio" aria-checked={draft.trip_type === tt.id}
              className={draft.trip_type === tt.id ? "is-on" : ""} onClick={() => set("trip_type", tt.id)}>{tt.label}</button>
          ))}
        </div>
      </Field>

      {draft.trip_type === "beach" && (
        <div className="brief__row">
          <Range label="Вода от" unit="°" min={18} max={30} value={draft.min_sea_c ?? 24} onChange={(v) => set("min_sea_c", v)} />
          <Range label="Воздух от" unit="°" min={15} max={35} value={draft.min_air_c ?? 25} onChange={(v) => set("min_air_c", v)} />
        </div>
      )}

      <Field field="transport" label="Транспорт">
        <select value={draft.transport_mode ?? "any"} disabled={draft.transport === "none"}
          onChange={e => set("transport_mode", e.target.value as TripBrief["transport_mode"])}>
          <option value="any">Самолёт или поезд</option><option value="flight">Самолёт</option><option value="train">Поезд</option>
        </select>
      </Field>
      <div className="brief__row">
        <Field label="Дорога до">
          <select value={draft.max_travel_hours ?? ""} onChange={(e) => set("max_travel_hours", e.target.value ? Number(e.target.value) : null)}>
            <option value="">без ограничений</option>
            {[4, 6, 8, 12].map((h) => <option key={h} value={h}>{h} ч</option>)}
          </select>
        </Field>
        <div className="toggles">
          <label className="toggle"><input type="checkbox" checked={draft.pets} onChange={(e) => set("pets", e.target.checked)} /> С питомцем</label>
          <label className="toggle"><input type="checkbox" checked={!!draft.visa_free_only} onChange={(e) => set("visa_free_only", e.target.checked)} /> Без визы</label>
          <label className="toggle" data-plan-field="transport_owner"><input type="checkbox" checked={draft.transport === "none"} onChange={(e) => set("transport", e.target.checked ? "none" : "included")} /> Только отель, дорога своя</label>
        </div>
      </div>

      {!!draft.interests?.length && (
        <Field label="Пожелания из запроса">
          <div className="kids">
            {draft.interests.map((i) => (
              <span key={i} className="chip chip--removable">
                {INTEREST_NAMES[i] ?? i}
                <button type="button" className="icon-btn" aria-label={`Убрать «${INTEREST_NAMES[i] ?? i}»`}
                  onClick={() => set("interests", draft.interests!.filter((x) => x !== i))}><X size={12} /></button>
              </span>
            ))}
          </div>
        </Field>
      )}

      <Field field="destination_scope" label="Место">
        <input value={draft.destination_scope ?? ""} placeholder="Любое направление" onChange={e => set("destination_scope", e.target.value || null)} />
      </Field>
      <div className="field" data-plan-field="visas" tabIndex={-1}><span className="field__label">Есть виза</span>
        <div className="toggles">{(["schengen", "us", "uk"] as const).map(v => <label key={v} className="toggle">
          <input type="checkbox" checked={draft.visas?.includes(v) ?? false} onChange={e => set("visas", e.target.checked ? [...(draft.visas ?? []),v] : (draft.visas ?? []).filter(x => x !== v))} />
          {{ schengen: "Шенген", us: "США", uk: "Великобритания" }[v]}
        </label>)}</div>
      </div>
      {!!draft.destination_scope && (
        <div className="excluded">
          <span className="hint">Ищу только: {draft.destination_scope[0].toUpperCase() + draft.destination_scope.slice(1)}</span>
          <button type="button" className="link" onClick={() => set("destination_scope", null)}>Искать везде</button>
        </div>
      )}

      {!!draft.excluded_destinations?.length && (
        <div className="excluded">
          <span className="hint">Исключено направлений: {draft.excluded_destinations.length}</span>
          <button type="button" className="link" onClick={() => set("excluded_destinations", [])}>Вернуть все</button>
        </div>
      )}

      <fieldset className="weights">
        <legend>Что важнее при сравнении</legend>
        {(Object.keys(DEFAULT_WEIGHTS) as (keyof typeof DEFAULT_WEIGHTS)[]).map((k) => (
          <Range key={k} label={WEIGHT_NAMES[k]} min={0} max={1} step={0.05} value={weights[k]} hideValue
            onChange={(v) => set("weights", { ...weights, [k]: v })} />
        ))}
      </fieldset>

      <div className={`brief__actions${dirty ? " is-dirty" : ""}`}>
        <button type="submit" className="btn btn--primary" disabled={!dirty || busy}>
          <RefreshCw size={16} /> Пересобрать план
        </button>
        {dirty && <button type="button" className="link" onClick={() => setDraft(brief)}>Отменить правки</button>}
      </div>
    </form>
  );
}

function Field({ label, assumed, children, field }: { label: string; assumed?: boolean; children: ReactNode; field?: string }) {
  return (
    <label data-plan-field={field} tabIndex={-1} className={`field${assumed ? " field--assumed" : ""}`}>
      <span className="field__label">{label}{assumed && <em>по умолчанию</em>}</span>
      {children}
    </label>
  );
}

function Stepper({ value, min, max, onChange }: { value: number; min: number; max: number; onChange: (v: number) => void }) {
  return (
    <span className="stepper">
      <button type="button" aria-label="Меньше" disabled={value <= min} onClick={() => onChange(value - 1)}><Minus size={14} /></button>
      <b>{value}</b>
      <button type="button" aria-label="Больше" disabled={value >= max} onClick={() => onChange(value + 1)}><Plus size={14} /></button>
    </span>
  );
}

function Range({ label, unit = "", min, max, step = 1, value, hideValue, onChange }: {
  label: string; unit?: string; min: number; max: number; step?: number; value: number; hideValue?: boolean; onChange: (v: number) => void;
}) {
  return (
    <label className="range">
      <span className="field__label">{label}{!hideValue && <b>{value}{unit}</b>}</span>
      <input type="range" min={min} max={max} step={step} value={value} onChange={(e) => onChange(Number(e.target.value))} />
    </label>
  );
}
