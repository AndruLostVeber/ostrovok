import type { BundleLabel, Visa } from "../types";

export const rub = (n: number) => `${Math.round(n).toLocaleString("ru-RU")} ₽`;

export const MONTHS = ["", "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь",
  "Октябрь", "Ноябрь", "Декабрь"];

// города вылета — российские города с международным аэропортом; тот же список у агента (rules.ORIGIN_TABLE) и в MCP
export const ORIGINS: { id: string; name: string }[] = [
  ["MOW", "Москва"], ["LED", "Санкт-Петербург"], ["ABA", "Абакан"], ["ARH", "Архангельск"], ["ASF", "Астрахань"],
  ["BAX", "Барнаул"], ["BQS", "Благовещенск"], ["VVO", "Владивосток"], ["OGZ", "Владикавказ"], ["VOG", "Волгоград"],
  ["GRV", "Грозный"], ["SVX", "Екатеринбург"], ["IJK", "Ижевск"], ["IKT", "Иркутск"], ["KZN", "Казань"],
  ["KGD", "Калининград"], ["KEJ", "Кемерово"], ["KJA", "Красноярск"], ["GDX", "Магадан"], ["MQF", "Магнитогорск"],
  ["MCX", "Махачкала"], ["MRV", "Минеральные Воды"], ["MMK", "Мурманск"], ["NBC", "Набережные Челны"],
  ["NAL", "Нальчик"], ["NJC", "Нижневартовск"], ["GOJ", "Нижний Новгород"], ["NOZ", "Новокузнецк"],
  ["OVB", "Новосибирск"], ["OMS", "Омск"], ["REN", "Оренбург"], ["PEE", "Пермь"], ["PES", "Петрозаводск"],
  ["PKC", "Петропавловск-Камчатский"], ["KUF", "Самара"], ["GSV", "Саратов"], ["AER", "Сочи"], ["STW", "Ставрополь"],
  ["SGC", "Сургут"], ["TOF", "Томск"], ["TJM", "Тюмень"], ["UUD", "Улан-Удэ"], ["ULV", "Ульяновск"], ["UFA", "Уфа"],
  ["KHV", "Хабаровск"], ["HMA", "Ханты-Мансийск"], ["CSY", "Чебоксары"], ["CEK", "Челябинск"], ["HTA", "Чита"],
  ["UUS", "Южно-Сахалинск"], ["YKS", "Якутск"], ["IAR", "Ярославль"],
].map(([id, name]) => ({ id, name }));

export const MEALS: Record<string, string> = { AI: "Всё включено", HB: "Завтрак и ужин", BB: "Завтраки", RO: "Без питания" };

export const LABELS: Record<BundleLabel, string> = { cheapest: "Выгодно", balanced: "Оптимально", comfort: "Комфорт" };

/** Время места события: ISO со смещением → «14 нояб, 06:45» по местному времени этого места. */
function local(iso: string) {
  const match = iso.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
  if (!match) return null;
  const [, y, mo, d, h, mi] = match;
  return { date: new Date(Number(y), Number(mo) - 1, Number(d)), time: `${h}:${mi}` };
}

export function day(iso?: string) {
  const l = iso ? local(iso) : null;
  return l ? l.date.toLocaleDateString("ru-RU", { day: "numeric", month: "short" }).replace(".", "") : "";
}

export function clock(iso?: string) {
  return iso ? local(iso)?.time ?? "" : "";
}

export function duration(minutes?: number) {
  if (!minutes) return "";
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return h ? `${h} ч${m ? ` ${m} мин` : ""}` : `${m} мин`;
}

export function hours(h: number) {
  return `${h.toLocaleString("ru-RU", { maximumFractionDigits: 1 })} ч`;
}

export function plural(n: number, one: string, few: string, many: string) {
  const mod10 = n % 10;
  const mod100 = n % 100;
  if (mod10 === 1 && mod100 !== 11) return one;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 10 || mod100 >= 20)) return few;
  return many;
}

export function visaLabel(visa: Visa): { text: string; tone: "ok" | "warn" | "err" } {
  switch (visa.regime) {
    case "none": return { text: "По России", tone: "ok" };
    case "free": return { text: "Без визы", tone: "ok" };
    case "on_arrival": return { text: "Виза по прилёту", tone: "ok" };
    case "evisa": return { text: "Э-виза заранее", tone: "warn" };
    case "held": return { text: visa.note || "Подойдёт имеющаяся виза", tone: "ok" };
    default: return { text: "Нужна виза", tone: "err" };
  }
}

/** Подпись к оценке гостей — шкала как на ostrovok.ru */
export function ratingLabel(r: number) {
  return r >= 9 ? "Превосходно" : r >= 8 ? "Отлично" : r >= 7 ? "Очень хорошо" : r >= 6 ? "Хорошо" : "Неплохо";
}

export const decimal = (n: number) => n.toLocaleString("ru-RU", { minimumFractionDigits: 1, maximumFractionDigits: 1 });

/** «126 026 ₽» → 126026 */
export const parseRub = (s: string) => Number(s.replace(/[^\d-]/g, "")) || 0;
