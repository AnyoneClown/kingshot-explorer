// The winter of the site: falling snow, the keep on its hill, the crystal of the brand.
// All of it is decoration (aria-hidden) drawn by the page itself: no picture files, no
// requests. Colours come from styles.css ("the sky", "the keep and its hills"), so the
// scene is a night with lit windows in the dark theme and a snow day in the light one.

/** Three layers of flakes behind the content of a `.sky` block. Still under reduced motion. */
export function Snowfall() {
  return (
    <div className="snow" aria-hidden="true">
      <i />
      <i />
      <i />
    </div>
  );
}

/** Three bars, one per letter of the alliance's name, crossed into a snow crystal. */
export function BrandMark({ size = 22 }: { size?: number }) {
  return (
    <svg className="brand-mark" width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path className="ray" d="M12 2.5v19M3.8 7.25l16.4 9.5M3.8 16.75l16.4-9.5" />
      <path className="ray" d="M9.6 3.9 12 6.2l2.4-2.3M9.6 20.1 12 17.8l2.4 2.3" />
      <circle className="ember" cx="12" cy="12" r="2.6" />
    </svg>
  );
}

function Pine({ x, y, scale = 1 }: { x: number; y: number; scale?: number }) {
  return (
    <g transform={`translate(${x} ${y}) scale(${scale})`}>
      <path className="pine" d="M0-62 13-38H7l12 20h-7L26 6H3v10h-6V6h-23l14-24h-7l12-20h-6z" />
      <path className="cap" d="M0-62 6-51c-3 2-4-1-6 1s-4-2-6 0zM-7-38l-6 10c4-2 6 1 9-1s5 1 9 0l-5-9zM-12-18l-7 12c5-3 8 1 12-1s8 2 13-1l-6-10z" />
    </g>
  );
}

const WALL_MERLONS = [1326, 1344, 1362, 1380, 1397];
const KEEP_MERLONS = [1408, 1424, 1440, 1456];
const TOWER_MERLONS = [1476, 1487, 1498];

/**
 * The keep under snow, at the right end of a strip of hills (x from 400 to 1600).
 * `crop="keep"` shows only the keep, for the foot of the side rail; the whole strip
 * anchors to its right end, so a narrow screen still shows the keep.
 */
export function KeepScene({ crop = "wide", className = "scene" }: { crop?: "wide" | "keep"; className?: string }) {
  return (
    <svg
      className={className}
      viewBox={crop === "keep" ? "1252 94 288 266" : "400 0 1200 360"}
      preserveAspectRatio={crop === "keep" ? "xMidYMax meet" : "xMaxYMax slice"}
      aria-hidden="true"
    >
      <path className="far" d="M0 250C180 205 330 215 520 245S860 200 1060 228s340-38 540-6v138H0z" />
      <Pine x={520} y={262} scale={0.6} />
      <Pine x={985} y={250} scale={0.6} />
      <path className="mid" d="M0 290c220-28 420 10 700-8s450-32 900 3v75H0z" />
      <Pine x={640} y={292} scale={0.95} />
      <Pine x={676} y={298} scale={0.7} />
      <Pine x={1060} y={292} scale={0.8} />
      <Pine x={1232} y={296} scale={0.95} />
      <Pine x={1262} y={304} scale={0.65} />

      {/* Curtain wall and gate. */}
      {WALL_MERLONS.map((x) => (
        <rect key={x} className="stone" x={x} y="228" width="10" height="10" />
      ))}
      <rect className="stone" x="1300" y="236" width="190" height="84" />
      <path className="gate" d="M1382 320v-26a14 14 0 0 1 28 0v26z" />
      <path className="window" d="M1387 320v-24a9 9 0 0 1 18 0v24z" opacity="0.55" />

      {/* Left turret with its cone roof. */}
      <rect className="stone" x="1288" y="196" width="34" height="124" />
      <path className="roof" d="M1280 198 1305 148l25 50z" />
      <path className="cap" d="M1305 148l13 26c-4 3-6-2-9 1s-5-3-8 0-5-2-9 0z" />
      <rect className="window" x="1301" y="214" width="8" height="15" rx="4" />

      {/* The great tower and its pennant. */}
      <path className="pole" d="M1437 142v-34" />
      <path className="pennant" d="M1438 108l22 6-22 7z" />
      {KEEP_MERLONS.map((x) => (
        <rect key={x} className="stone" x={x} y="140" width="10" height="12" />
      ))}
      <rect className="stone" x="1408" y="150" width="58" height="170" />
      <rect className="window" x="1432" y="176" width="10" height="20" rx="5" />
      <rect className="window" x="1419" y="232" width="7" height="13" rx="3.5" />
      <rect className="window" x="1448" y="258" width="7" height="13" rx="3.5" />

      {/* The far tower. */}
      {TOWER_MERLONS.map((x) => (
        <rect key={x} className="stone" x={x} y="198" width="7" height="10" />
      ))}
      <rect className="stone" x="1476" y="206" width="29" height="114" />
      <rect className="window" x="1487" y="228" width="7" height="12" rx="3.5" />

      {/* Snow lying on every ledge. */}
      {WALL_MERLONS.map((x) => (
        <rect key={x} className="cap" x={x - 1} y="225.5" width="12" height="4" rx="2" />
      ))}
      {KEEP_MERLONS.map((x) => (
        <rect key={x} className="cap" x={x - 1} y="137.5" width="12" height="4" rx="2" />
      ))}
      {TOWER_MERLONS.map((x) => (
        <rect key={x} className="cap" x={x - 1} y="195.5" width="9" height="4" rx="2" />
      ))}

      <Pine x={1540} y={306} scale={0.9} />
      <Pine x={1572} y={314} scale={0.6} />
      <path className="near" d="M0 330c260-22 520 8 820-8s500-22 780-4v42H0z" />
    </svg>
  );
}

/** The edge of a snowdrift, laid along the foot of a `.sky` block: what follows rests on it. */
export function Drift({ className }: { className: string }) {
  return (
    <svg className={className} viewBox="0 0 1200 60" preserveAspectRatio="none" aria-hidden="true">
      <path d="M0 38C150 12 310 14 470 30s300 22 440 6 200-22 290-10v34H0z" />
    </svg>
  );
}
