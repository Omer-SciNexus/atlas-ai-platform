import { Building2, Database, FileSearch, Hash, type LucideIcon, Wrench } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import type { ToolRisk } from "@/lib/api/types";

import type { Outgoing } from "./agent";

const TOOL_ICONS: Record<string, LucideIcon> = {
  search_documents: FileSearch,
  query_analytics: Database,
  send_slack_message: Hash,
  create_crm_note: Building2,
};

export function ToolIcon({ tool, className }: { tool: string; className?: string }) {
  const Icon = TOOL_ICONS[tool] ?? Wrench;
  return <Icon aria-hidden className={className} strokeWidth={1.75} />;
}

/** Read tools run on their own; write tools wait for a person. */
export function RiskBadge({ risk }: { risk: ToolRisk }) {
  return risk === "write" ? (
    <Badge tone="warn">Write · needs approval</Badge>
  ) : (
    <Badge>Read only</Badge>
  );
}

/** Exactly what a write action sends, laid out like the message or note it becomes. */
export function OutgoingPreview({ value }: { value: Outgoing }) {
  const [label, target, body] =
    value.kind === "slack"
      ? ["Slack channel", value.channel, value.text]
      : ["CRM company", value.company, value.note];
  return (
    <div className="overflow-hidden rounded-lg border border-line bg-surface">
      <div className="flex items-center gap-2 border-b border-line bg-subtle/60 px-3 py-2 text-xs">
        <span className="text-muted">{label}</span>
        <span className="truncate font-medium">{target}</span>
      </div>
      <p className="px-3 py-2.5 text-[13px] leading-6 break-words whitespace-pre-wrap">{body}</p>
    </div>
  );
}
