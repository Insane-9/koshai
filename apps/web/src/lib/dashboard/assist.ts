import { interpretLayout } from "./agent";
import { sameSpec, type DashboardSpec, type WidgetInfo } from "./spec";

const TO_TOP = /^move .+ to the top$/i;

/** "A to the top, B to the top" means A first, but each move lands above the last. Run those moves in reverse. */
function topFirst(commands: string[]): string[] {
  const moves = commands.filter((c) => TO_TOP.test(c.trim()));
  return commands.map((c) => (TO_TOP.test(c.trim()) ? moves.pop() ?? c : c));
}

/** Run suggested commands through the same rules as typed text. Anything the rules refuse or cannot read is dropped. */
export function applyCommands(commands: string[], current: DashboardSpec, infos: WidgetInfo[]): { spec: DashboardSpec; changes: string[] } {
  let spec = current;
  const changes: string[] = [];
  for (const command of topFirst(commands.slice(0, 8))) {
    const result = interpretLayout(command, spec, infos);
    if (result.outcome !== "changed") continue;
    spec = result.spec;
    changes.push(...result.changes);
  }
  return sameSpec(spec, current) ? { spec: current, changes: [] } : { spec, changes };
}
