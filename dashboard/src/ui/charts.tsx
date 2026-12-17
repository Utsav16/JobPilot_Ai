// Charts, hand-built in SVG per the dataviz skill: thin marks (columns/bars <= 24px, 4px rounded data end,
// square at the baseline), hairline solid grid, a 1.5px dashed reference line that ends in its name and number,
// selective direct labels, a per-mark hover/focus tooltip with a hit area larger than the mark, keyboard
// navigation, and a table view for every chart. Every chart here is a single series in slot 1 (blue), so none
// needs a legend; the card title names what is plotted. Text uses text inks, never the series colour.
import { useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from 'react';
import { niceTicks } from '../lib/stats';
import { fmtPct } from './common';

function useWidth<T extends HTMLElement>(fallback = 640): [RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [w, setW] = useState(fallback);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => {
      const cw = Math.round(el.clientWidth);
      if (cw > 0) setW(Math.max(260, cw));
    };
    update();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

/** Keyboard model shared by the charts: the chart is one tab stop; arrows move between marks. */
function useActive(n: number, axis: 'x' | 'y') {
  const [active, setActive] = useState<number | null>(null);
  const prev = axis === 'x' ? 'ArrowLeft' : 'ArrowUp';
  const next = axis === 'x' ? 'ArrowRight' : 'ArrowDown';
  const onKeyDown = (e: KeyboardEvent) => {
    if (n === 0) return;
    let i = active;
    if (e.key === next) i = Math.min(n - 1, (active ?? -1) + 1);
    else if (e.key === prev) i = Math.max(0, (active ?? n) - 1);
    else if (e.key === 'Home') i = 0;
    else if (e.key === 'End') i = n - 1;
    else if (e.key === 'Escape') i = null;
    else return;
    e.preventDefault();
    setActive(i);
  };
  return {
    active, setActive,
    handlers: {
      tabIndex: 0,
      onKeyDown,
      onFocus: () => setActive((a) => (a === null ? (axis === 'x' ? n - 1 : 0) : a)),
      onBlur: () => setActive(null),
    },
  };
}

function Tooltip({ x, y, width, value, label, detail, below }: { x: number; y: number; width: number; value: ReactNode; label: ReactNode; detail?: ReactNode; below?: boolean }) {
  const left = Math.min(Math.max(x, 90), width - 90);
  return (
    <div className={below ? 'tip tip-below' : 'tip'} style={{ left: `${left}px`, top: `${y}px` }} role="status">
      <div className="tip-value">{value}</div>
      <div className="tip-label">{label}</div>
      {detail && <div className="tip-detail">{detail}</div>}
    </div>
  );
}

/** Column with a 4px rounded top (data end) and a square bottom (baseline). */
function columnPath(x: number, yTop: number, w: number, h: number): string {
  const r = Math.min(4, w / 2, h);
  const yb = yTop + h;
  return `M${x},${yb}V${yTop + r}Q${x},${yTop} ${x + r},${yTop}H${x + w - r}Q${x + w},${yTop} ${x + w},${yTop + r}V${yb}Z`;
}

/** Horizontal bar with a 4px rounded right end (data end) and a square left end (baseline). */
function barPath(x: number, y: number, w: number, h: number): string {
  const r = Math.min(4, h / 2, w);
  return `M${x},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h - r}Q${x + w},${y + h} ${x + w - r},${y + h}H${x}Z`;
}

// ------------------------------------------------------------------ card with table view

export function ChartCard({ id, title, subtitle, table, children, className }: { id: string; title: string; subtitle?: ReactNode; table: ReactNode; children: ReactNode; className?: string }) {
  const [showTable, setShowTable] = useState(false);
  return (
    <figure className={'card chart-card ' + (className ?? '')} aria-labelledby={id + '-title'} data-chart={id}>
      <figcaption className="chart-head">
        <div>
          <h3 id={id + '-title'}>{title}</h3>
          {subtitle && <p className="sub">{subtitle}</p>}
        </div>
        <button type="button" className="btn btn-sm" aria-pressed={showTable} data-action="toggle-table" onClick={() => setShowTable((v) => !v)}>
          {showTable ? 'Chart view' : 'Table view'}
        </button>
      </figcaption>
      {showTable ? <div className="table-wrap">{table}</div> : children}
    </figure>
  );
}

// ------------------------------------------------------------------ columns per day + reference line

export interface ColumnDatum { key: string; label: string; value: number; detail?: string }

export function ColumnChart({ data, format, axisFormat, refLine, height = 220, ariaLabel }: {
  data: ColumnDatum[];
  format: (v: number) => string;
  axisFormat?: (v: number) => string;
  refLine?: { value: number; name: string };
  height?: number;
  ariaLabel: string;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const { active, setActive, handlers } = useActive(data.length, 'x');
  const M = { top: 24, right: refLine ? 92 : 16, bottom: 30, left: 48 };
  const pw = Math.max(40, width - M.left - M.right);
  const ph = height - M.top - M.bottom;
  const values = data.map((d) => d.value);
  const { top, ticks } = niceTicks(Math.max(refLine?.value ?? 0, ...values, 0) * 1.12 || 1);
  const y = (v: number) => M.top + ph - (Math.max(0, v) / top) * ph;
  const band = pw / Math.max(1, data.length);
  const bw = Math.max(2, Math.min(24, band - 2, band * 0.72));
  const cxOf = (i: number) => M.left + i * band + band / 2;
  const every = Math.max(1, Math.ceil(58 / band));
  const iMax = values.length ? values.indexOf(Math.max(...values)) : -1;
  const iLast = data.length - 1;
  const labelled = [...new Set([iMax, iLast])].filter((i) => i >= 0 && data[i].value > 0);
  const fmtAxis = axisFormat ?? format;
  const a = active !== null ? data[active] : null;

  return (
    <div className="chart" ref={ref}>
      <svg className="chart-svg" width={width} height={height} role="img" aria-label={ariaLabel} {...handlers}>
        <g className="grid">
          {ticks.map((t) => <line key={t} x1={M.left} x2={M.left + pw} y1={y(t)} y2={y(t)} />)}
        </g>
        <g className="axis-text">
          {ticks.map((t) => <text key={t} x={M.left - 8} y={y(t)} dy="0.32em" textAnchor="end">{fmtAxis(t)}</text>)}
        </g>
        <line className="baseline" x1={M.left} x2={M.left + pw} y1={y(0)} y2={y(0)} />
        <g>
          {data.map((d, i) => d.value > 0 && (
            <path key={d.key} className={i === active ? 'mark mark-active' : 'mark'} d={columnPath(cxOf(i) - bw / 2, y(d.value), bw, y(0) - y(d.value))} />
          ))}
        </g>
        {refLine && (
          <g className="refline">
            <line x1={M.left} x2={M.left + pw} y1={y(refLine.value)} y2={y(refLine.value)} />
            <text x={M.left + pw + 8} y={y(refLine.value)} dy="-0.25em">{refLine.name}</text>
            <text x={M.left + pw + 8} y={y(refLine.value)} dy="1.05em" className="refline-value">{format(refLine.value)}</text>
          </g>
        )}
        <g className="value-text">
          {labelled.map((i) => <text key={i} x={cxOf(i)} y={y(data[i].value) - 7} textAnchor="middle">{format(data[i].value)}</text>)}
        </g>
        <g className="axis-text">
          {data.map((d, i) => (iLast - i) % every === 0 && (
            <text key={d.key} x={cxOf(i)} y={height - 10} textAnchor="middle">{d.label}</text>
          ))}
        </g>
        <g className="hits">
          {data.map((d, i) => (
            <rect key={d.key} x={M.left + i * band} y={M.top - 8} width={band} height={ph + 8} onPointerEnter={() => setActive(i)} onPointerMove={() => setActive(i)} onPointerLeave={() => setActive(null)} />
          ))}
        </g>
      </svg>
      {a && active !== null && (
        <Tooltip x={cxOf(active)} y={Math.min(y(a.value), y(0) - 4) - 10} width={width} value={format(a.value)} label={a.label}
          detail={[a.detail, refLine ? `${fmtPct(refLine.value > 0 ? a.value / refLine.value : null)} of ${refLine.name.toLowerCase()}` : null].filter(Boolean).join(' · ')} />
      )}
      <p className="sr-only" aria-live="polite">{a ? `${a.label}: ${format(a.value)}` : ''}</p>
    </div>
  );
}

// ------------------------------------------------------------------ funnel (horizontal bars)

export interface BarDatum { key: string; label: string; value: number; detail?: string }

export function BarChart({ data, format, ariaLabel }: { data: BarDatum[]; format: (v: number) => string; ariaLabel: string }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const { active, setActive, handlers } = useActive(data.length, 'y');
  const rowH = 34;
  const barH = 20;
  const M = { top: 6, right: 56, bottom: 6, left: 112 };
  const height = M.top + data.length * rowH + M.bottom;
  const pw = Math.max(40, width - M.left - M.right);
  const max = Math.max(1, ...data.map((d) => d.value));
  const x = (v: number) => (Math.max(0, v) / max) * pw;
  const a = active !== null ? data[active] : null;
  return (
    <div className="chart" ref={ref}>
      <svg className="chart-svg" width={width} height={height} role="img" aria-label={ariaLabel} {...handlers}>
        {data.map((d, i) => {
          const yRow = M.top + i * rowH;
          const yBar = yRow + (rowH - barH) / 2;
          return (
            <g key={d.key}>
              <text className="row-label" x={0} y={yRow + rowH / 2} dy="0.32em">{d.label}</text>
              {d.value > 0 && <path className={i === active ? 'mark mark-active' : 'mark'} d={barPath(M.left, yBar, x(d.value), barH)} />}
              <text className="value-text-plain" x={M.left + x(d.value) + 8} y={yRow + rowH / 2} dy="0.32em">{format(d.value)}</text>
            </g>
          );
        })}
        <line className="baseline" x1={M.left} x2={M.left} y1={M.top} y2={height - M.bottom} />
        <g className="hits">
          {data.map((d, i) => (
            <rect key={d.key} x={0} y={M.top + i * rowH} width={width} height={rowH} onPointerEnter={() => setActive(i)} onPointerMove={() => setActive(i)} onPointerLeave={() => setActive(null)} />
          ))}
        </g>
      </svg>
      {a && active !== null && (
        <Tooltip x={M.left + Math.max(40, x(a.value) / 2)} y={M.top + active * rowH + 2} width={width} value={format(a.value)} label={a.label} detail={a.detail} />
      )}
      <p className="sr-only" aria-live="polite">{a ? `${a.label}: ${format(a.value)}` : ''}</p>
    </div>
  );
}

// ------------------------------------------------------------------ rate with 95% interval (dot + whisker)

export interface IntervalDatum { key: string; label: string; n: number; k: number; p: number; lo: number; hi: number }

export function IntervalChart({ data, reference, ariaLabel }: { data: IntervalDatum[]; reference?: { value: number; name: string }; ariaLabel: string }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const { active, setActive, handlers } = useActive(data.length, 'y');
  const rowH = 32;
  const M = { top: 26, right: 52, bottom: 28, left: 150 };
  const height = M.top + data.length * rowH + M.bottom;
  const pw = Math.max(60, width - M.left - M.right);
  const x = (v: number) => M.left + Math.min(1, Math.max(0, v)) * pw;
  const ticks = [0, 0.25, 0.5, 0.75, 1];
  const yOf = (i: number) => M.top + i * rowH + rowH / 2;
  const a = active !== null ? data[active] : null;
  const short = (s: string) => (s.length > 18 ? s.slice(0, 17) + '…' : s);
  return (
    <div className="chart" ref={ref}>
      <svg className="chart-svg" width={width} height={height} role="img" aria-label={ariaLabel} {...handlers}>
        <g className="grid">
          {ticks.map((t) => <line key={t} x1={x(t)} x2={x(t)} y1={M.top - 6} y2={height - M.bottom} />)}
        </g>
        <g className="axis-text">
          {ticks.map((t) => <text key={t} x={x(t)} y={height - 8} textAnchor="middle">{fmtPct(t)}</text>)}
        </g>
        {reference && Number.isFinite(reference.value) && (
          <g className="refline">
            <line x1={x(reference.value)} x2={x(reference.value)} y1={M.top - 6} y2={height - M.bottom} />
            <text x={x(reference.value)} y={M.top - 12} textAnchor="middle">{`${reference.name} ${fmtPct(reference.value)}`}</text>
          </g>
        )}
        {data.map((d, i) => (
          <g key={d.key} className={i === active ? 'interval interval-active' : 'interval'}>
            <text className="row-label" x={0} y={yOf(i)} dy="0.32em">
              {short(d.label)}
              <tspan className="row-sub">{`  n=${d.n}`}</tspan>
            </text>
            <line className="whisker" x1={x(d.lo)} x2={x(d.hi)} y1={yOf(i)} y2={yOf(i)} />
            <circle className="dot" cx={x(d.p)} cy={yOf(i)} r={5} />
            <text className="value-text-plain" x={x(d.hi) + 8} y={yOf(i)} dy="0.32em">{fmtPct(d.p)}</text>
          </g>
        ))}
        <g className="hits">
          {data.map((d, i) => (
            <rect key={d.key} x={0} y={M.top + i * rowH} width={width} height={rowH} onPointerEnter={() => setActive(i)} onPointerMove={() => setActive(i)} onPointerLeave={() => setActive(null)} />
          ))}
        </g>
      </svg>
      {a && active !== null && (
        <Tooltip x={x(a.p)} y={yOf(active) - 12} width={width} value={`${fmtPct(a.p)} replied`} label={a.label}
          detail={`${a.k} of ${a.n} · 95% CI ${fmtPct(a.lo)}–${fmtPct(a.hi)}`} />
      )}
      <p className="sr-only" aria-live="polite">{a ? `${a.label}: ${fmtPct(a.p)}, ${a.k} of ${a.n}, 95% interval ${fmtPct(a.lo)} to ${fmtPct(a.hi)}` : ''}</p>
    </div>
  );
}

// ------------------------------------------------------------------ eval scores: one row per playbook, a dot per version

export interface StripPoint { key: string; version: number; score: number; n: number; status: 'active' | 'candidate' | 'retired' | 'unknown'; at: string; safety: string }
export interface StripRow { key: string; label: string; points: StripPoint[]; active: StripPoint | null; bar: number | null }

const STATUS_WORD: Record<StripPoint['status'], string> = { active: 'in use', candidate: 'candidate', retired: 'retired', unknown: 'not recorded' };

/**
 * Dot strip (emphasis form): the version in use is the accent dot with its value labelled; other versions are
 * de-emphasis gray, candidates hollow (shape as the second channel). A short dashed tick marks the bar a candidate
 * must beat (in use + 0.03). One score axis, shared by every row; zoomed to 50–100% when every score is above 50%.
 */
export function EvalStrip({ rows, ariaLabel, fmtWhen }: { rows: StripRow[]; ariaLabel: string; fmtWhen: (iso: string) => string }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const flat = rows.flatMap((r, ri) => r.points.map((p) => ({ r, ri, p })));
  const { active, setActive, handlers } = useActive(flat.length, 'x');
  const rowH = 36;
  const M = { top: 28, right: 64, bottom: 30, left: Math.min(190, Math.max(130, width * 0.28)) };
  const height = M.top + rows.length * rowH + M.bottom;
  const pw = Math.max(80, width - M.left - M.right);
  const lo = flat.every((f) => f.p.score >= 0.5) ? 0.5 : 0;
  const x = (v: number) => M.left + ((Math.min(1, Math.max(lo, v)) - lo) / (1 - lo)) * pw;
  const ticks: number[] = [];
  for (let t = lo; t <= 1.0001; t += lo === 0.5 ? 0.1 : 0.25) ticks.push(Math.round(t * 100) / 100);
  const yOf = (i: number) => M.top + i * rowH + rowH / 2;
  const a = active !== null ? flat[active] : null;
  const short = (s: string) => (s.length > 24 ? s.slice(0, 23) + '…' : s);
  return (
    <div className="chart" ref={ref}>
      <svg className="chart-svg" width={width} height={height} role="img" aria-label={ariaLabel} {...handlers}>
        <g className="grid">{ticks.map((t) => <line key={t} x1={x(t)} x2={x(t)} y1={M.top - 6} y2={height - M.bottom} />)}</g>
        <g className="axis-text">{ticks.map((t) => <text key={t} x={x(t)} y={height - 8} textAnchor="middle">{fmtPct(t)}</text>)}</g>
        {rows.map((r, ri) => (
          <g key={r.key}>
            <text className="row-label" x={0} y={yOf(ri)} dy="0.32em">{short(r.label)}</text>
            {r.bar !== null && (
              <g className="refline refline-tick">
                <line x1={x(r.bar)} x2={x(r.bar)} y1={yOf(ri) - 11} y2={yOf(ri) + 11} />
              </g>
            )}
          </g>
        ))}
        {flat.map(({ p, ri }, i) => (
          <circle key={p.key} cx={x(p.score)} cy={yOf(ri)} r={i === active ? 6.5 : 5}
            className={p.status === 'active' ? 'dot' : p.status === 'candidate' ? 'dot-hollow' : 'dot-muted'} />
        ))}
        <g className="value-text">
          {rows.map((r, ri) => r.active && <text key={r.key} x={M.left + pw + M.right - 4} y={yOf(ri)} dy="0.32em" textAnchor="end">{fmtPct(r.active.score)}</text>)}
        </g>
        <text className="axis-title" x={M.left + pw + M.right - 4} y={M.top - 12} textAnchor="end">in use</text>
        <g className="hits">
          {flat.map(({ p, ri }, i) => (
            <rect key={p.key} x={x(p.score) - 12} y={yOf(ri) - 14} width={24} height={28} onPointerEnter={() => setActive(i)} onPointerMove={() => setActive(i)} onPointerLeave={() => setActive(null)} />
          ))}
        </g>
      </svg>
      {a && (
        <Tooltip x={x(a.p.score)} y={yOf(a.ri) - 14} width={width} value={fmtPct(a.p.score)} label={`${a.r.label} v${a.p.version} · ${STATUS_WORD[a.p.status]}`}
          detail={[`${a.p.n} cases`, a.p.safety, fmtWhen(a.p.at), a.r.bar !== null && a.p.status === 'candidate' ? `bar to beat ${fmtPct(a.r.bar)}` : null].filter(Boolean).join(' · ')} />
      )}
      <p className="sr-only" aria-live="polite">{a ? `${a.r.label} version ${a.p.version}, ${STATUS_WORD[a.p.status]}: ${fmtPct(a.p.score)} on ${a.p.n} cases` : ''}</p>
    </div>
  );
}
