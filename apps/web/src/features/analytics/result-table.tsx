import type { Cell } from "@/lib/api/types";
import { columnKind, formatCell, isNumeric } from "@/lib/chart";
import { cn } from "@/lib/cn";

import { columnTitle } from "./result";

/**
 * The rows of a query. It scrolls inside its own box (both ways), so a wide result does not
 * widen the page, and the header stays in view.
 */
export function ResultTable({ columns, rows }: { columns: string[]; rows: Cell[][] }) {
  const kinds = columns.map((name, index) => columnKind(name, rows.map((row) => row[index])));

  return (
    <div className="max-h-[26rem] overflow-auto rounded-xl border border-line bg-surface">
      <table className="w-full text-left text-[13px]">
        <thead className="sticky top-0 z-[1] bg-subtle">
          <tr>
            {columns.map((name, index) => (
              <th
                key={name}
                scope="col"
                title={name}
                className={cn(
                  "h-9 border-b border-line px-3 text-xs font-medium whitespace-nowrap text-muted",
                  isNumeric(kinds[index]!) && "text-right",
                )}
              >
                {columnTitle(name)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {rows.map((row, rowIndex) => (
            <tr key={rowIndex} className="hover:bg-subtle/70">
              {row.map((value, index) => (
                <td
                  key={index}
                  className={cn(
                    "px-3 py-2 whitespace-nowrap",
                    isNumeric(kinds[index]!) && "text-right font-mono text-xs tabular-nums",
                    value === null && "text-faint",
                  )}
                >
                  {formatCell(value, kinds[index]!)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
