import type { Season } from "../../lib/season";

// Небо — градиентом в CSS, здесь только плоские формы: солнце, земля, снег. Начало координат — левый верх 360×168.
const SNOW: [number, number, number][] = [
  [24, 18, 1.6], [62, 40, 2.2], [98, 12, 1.4], [140, 32, 2], [176, 8, 1.6], [214, 44, 2.3], [250, 20, 1.5], [330, 30, 1.8],
  [40, 66, 1.4], [120, 72, 1.8], [196, 62, 1.5], [268, 74, 2], [316, 64, 1.6], [84, 90, 2], [156, 98, 1.4], [230, 94, 1.8],
];

function Sun({ cx, cy, r, color }: { cx: number; cy: number; r: number; color: string }) {
  return (
    <g className="scene__sun">
      <circle cx={cx} cy={cy} r={r * 2.4} fill="#fff6c4" opacity=".14" />
      <circle cx={cx} cy={cy} r={r * 1.6} fill="#fff6c4" opacity=".22" />
      <circle cx={cx} cy={cy} r={r} fill={color} />
    </g>
  );
}

/** Сезонная картинка под карточкой «Куда»: минимум деталей, только то, что узнаётся с первого взгляда. */
export function SeasonScene({ season }: { season: Season }) {
  return (
    <svg className="scene" viewBox="0 0 360 168" preserveAspectRatio="xMidYMax slice" aria-hidden>
      {season === "summer" && (
        <>
          <Sun cx={296} cy={46} r={19} color="#ffd34d" />
          <path d="M0 122 Q45 115 90 122 T180 122 T270 122 T360 122 V168 H0Z" fill="#1c84cc" />
          <path d="M0 134 Q45 128 90 134 T180 134 T270 134 T360 134 V168 H0Z" fill="#136fb6" />
          <path d="M0 154 Q90 145 180 151 T360 148 V168 H0Z" fill="#f2d7a2" />
        </>
      )}
      {season === "winter" && (
        <>
          <circle cx={292} cy={44} r={30} fill="#ffffff" opacity=".12" />
          <circle cx={292} cy={44} r={15} fill="#f3f6fb" opacity=".9" />
          <path d="M0 118 L48 96 L84 112 L132 82 L186 116 L236 92 L286 114 L330 98 L360 108 V168 H0Z" fill="#c9d8ec" opacity=".85" />
          <path d="M0 130 C60 116 120 120 180 132 C240 144 300 122 360 126 V168 H0Z" fill="#e6eef8" />
          <path d="M0 148 C90 136 170 142 250 150 C300 154 330 146 360 146 V168 H0Z" fill="#f7f9fd" />
          {[0, 1].map((layer) => (
            <g key={layer} className={`scene__snow scene__snow--${layer}`} fill="#fff">
              {SNOW.map(([x, y, r]) => <circle key={`${x}-${y}`} cx={(x + layer * 18) % 360} cy={y} r={r} opacity=".85" />)}
            </g>
          ))}
        </>
      )}
      {season === "spring" && (
        <>
          <Sun cx={296} cy={46} r={17} color="#ffe27a" />
          <path d="M0 124 C70 104 140 110 200 124 C260 138 310 114 360 118 V168 H0Z" fill="#7cc77a" />
          <path d="M0 144 C80 130 160 136 240 146 C290 152 330 140 360 140 V168 H0Z" fill="#5aaf5c" />
        </>
      )}
      {season === "autumn" && (
        <>
          <Sun cx={292} cy={72} r={18} color="#ffe3a3" />
          <path d="M0 124 C70 106 140 112 200 126 C260 140 310 116 360 120 V168 H0Z" fill="#c56a35" />
          <path d="M0 144 C80 130 160 136 240 146 C290 152 330 140 360 140 V168 H0Z" fill="#9c4d27" />
        </>
      )}
    </svg>
  );
}
