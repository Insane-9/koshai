import type { WidgetSize } from "./spec";

const COLUMNS: Record<WidgetSize, number> = { quarter: 3, third: 4, half: 6, wide: 8, full: 12 };

/** Column spans on wide screens. A row left short by a hidden widget shares out the space, so there are no gaps. */
export function fillRows(sizes: WidgetSize[]): number[] {
  const spans = sizes.map((s) => COLUMNS[s]);
  let start = 0;
  let used = 0;
  const close = (end: number) => {
    const count = end - start;
    if (count > 1 && used < 12) for (let i = 0; i < 12 - used; i++) spans[start + (i % count)]! += 1;
    start = end;
    used = 0;
  };
  sizes.forEach((s, i) => {
    if (used + COLUMNS[s] > 12) close(i);
    used += COLUMNS[s];
  });
  close(sizes.length);
  return spans;
}
