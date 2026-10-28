import { useCallback, useState } from "react";

const PREFS_KEY = "odin.prefs";

/** Профиль без учётной записи: живёт только в этом браузере. Имя агент видит в системном промпте. */
export interface Prefs {
  name: string;
}

const DEFAULTS: Prefs = { name: "" };

function read(): Prefs {
  try {
    const saved = JSON.parse(localStorage.getItem(PREFS_KEY) ?? "{}");
    return { name: typeof saved.name === "string" ? saved.name : DEFAULTS.name };
  } catch {
    return DEFAULTS;
  }
}

export function usePrefs() {
  const [prefs, setPrefs] = useState<Prefs>(read);
  const update = useCallback((patch: Partial<Prefs>) => {
    setPrefs((p) => {
      const next = { ...p, ...patch };
      try {
        localStorage.setItem(PREFS_KEY, JSON.stringify(next));
      } catch {
        /* приватный режим — настройки живут до перезагрузки */
      }
      return next;
    });
  }, []);
  return [prefs, update] as const;
}

export type UpdatePrefs = ReturnType<typeof usePrefs>[1];
