"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState } from "react";

import { Page } from "@/components/shell";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { ErrorNotice } from "@/components/ui/notice";
import { Spinner } from "@/components/ui/spinner";
import { deleteDocument } from "@/lib/api/endpoints";
import { queryKeys, useCan, useDocuments } from "@/lib/api/hooks";
import type { AtlasDocument } from "@/lib/api/types";
import { cn } from "@/lib/cn";
import { formatBytes, formatDateTime, formatRelativeTime } from "@/lib/format";

import { fileExtension } from "./files";
import { UploadZone } from "./upload-zone";

const TYPE_LABELS: Record<string, string> = {
  ".txt": "TXT",
  ".md": "MD",
  ".markdown": "MD",
  ".html": "HTML",
  ".htm": "HTML",
  ".pdf": "PDF",
};

function StatusBadge({ document }: { document: AtlasDocument }) {
  switch (document.status) {
    case "pending":
      return <Badge>Waiting</Badge>;
    case "processing":
      return <Badge icon={<Spinner className="size-3 text-muted" />}>Preparing</Badge>;
    case "ready":
      return <Badge tone="ok">Ready</Badge>;
    case "failed":
      return <Badge tone="danger">Failed</Badge>;
  }
}

const HEAD = "h-9 px-3 text-xs font-medium whitespace-nowrap text-muted";
const CELL = "px-3 py-2.5 whitespace-nowrap text-muted tabular-nums";

function DocumentRow({
  document,
  canDelete,
  onDelete,
}: {
  document: AtlasDocument;
  canDelete: boolean;
  onDelete: () => void;
}) {
  const size = formatBytes(document.size_bytes);
  const hasOwnTitle = document.title !== document.filename;
  return (
    <tr className="transition-colors hover:bg-subtle/70">
      {/* max-w-0 lets this cell take the free width and still cut long names short. */}
      <td className="w-full max-w-0 py-2.5 pr-3 pl-4">
        <div className="flex items-center gap-3">
          <span
            aria-hidden
            className="flex h-7 w-10 shrink-0 items-center justify-center rounded-md border border-line bg-subtle font-mono text-[10px] font-semibold tracking-wide text-muted"
          >
            {TYPE_LABELS[fileExtension(document.filename)] ?? "FILE"}
          </span>
          <div className="min-w-0">
            <p className="truncate font-medium" title={document.title}>
              {document.title}
            </p>
            {/* The file name is worth a line only when the title differs from it. */}
            <p className={cn("truncate text-xs text-muted", !hasOwnTitle && "md:hidden")}>
              {hasOwnTitle && document.filename}
              <span className="md:hidden">
                {hasOwnTitle && " · "}
                {size}
              </span>
            </p>
            {document.status === "failed" && document.error && (
              <p className="mt-0.5 text-xs whitespace-normal text-danger">{document.error}</p>
            )}
          </div>
        </div>
      </td>
      <td className={`${CELL} hidden text-right md:table-cell`}>{size}</td>
      <td className={`${CELL} hidden text-right md:table-cell`}>
        {document.status === "ready" ? document.chunk_count.toLocaleString("en") : "–"}
      </td>
      <td className={`${CELL} hidden sm:table-cell`}>
        <time dateTime={document.created_at} title={formatDateTime(document.created_at)}>
          {formatRelativeTime(document.created_at)}
        </time>
      </td>
      <td className="px-3 py-2.5">
        <StatusBadge document={document} />
      </td>
      {canDelete && (
        <td className="py-2.5 pr-2">
          <Button
            variant="ghost"
            size="icon"
            aria-label={`Delete ${document.title}`}
            onClick={onDelete}
            className="hover:bg-danger-soft hover:text-danger"
          >
            <Trash2 aria-hidden className="size-4" />
          </Button>
        </td>
      )}
    </tr>
  );
}

export function DocumentsView() {
  const canWrite = useCan("documents:write");
  const documents = useDocuments();
  const queryClient = useQueryClient();
  const [toDelete, setToDelete] = useState<AtlasDocument | null>(null);

  const remove = useMutation({
    mutationFn: (document: AtlasDocument) => deleteDocument(document.id),
    onSuccess: () => setToDelete(null),
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.documents }),
  });

  const items = documents.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <Page
      title="Documents"
      description="The files Atlas answers from. Only people in your organization can see them."
    >
      {canWrite && (
        <div className="mb-6">
          <UploadZone />
        </div>
      )}

      {documents.isPending && (
        <p className="flex items-center gap-2 py-10 text-[13px] text-muted" role="status">
          <Spinner className="size-3.5" /> Loading documents…
        </p>
      )}
      {documents.isError && <ErrorNotice error={documents.error} />}

      {documents.isSuccess && items.length === 0 && (
        <div className="rounded-xl border border-line px-6 py-14 text-center">
          <p className="text-sm font-medium">No documents yet</p>
          <p className="mx-auto mt-1 max-w-sm text-[13px] leading-5 text-muted">
            {canWrite
              ? "Upload a file above. It is ready for questions a few seconds later."
              : "Your role can read documents but not upload them. Ask an editor or admin to add some."}
          </p>
        </div>
      )}

      {items.length > 0 && (
        <div className="overflow-hidden rounded-xl border border-line bg-surface">
          <table className="w-full text-left text-[13px]">
            <thead>
              <tr className="border-b border-line bg-subtle/60">
                <th scope="col" className={`${HEAD} pl-4`}>
                  Name
                </th>
                <th scope="col" className={`${HEAD} hidden text-right md:table-cell`}>
                  Size
                </th>
                <th scope="col" className={`${HEAD} hidden text-right md:table-cell`}>
                  Passages
                </th>
                <th scope="col" className={`${HEAD} hidden sm:table-cell`}>
                  Added
                </th>
                <th scope="col" className={HEAD}>
                  Status
                </th>
                {canWrite && (
                  <th scope="col" className="w-10">
                    <span className="sr-only">Actions</span>
                  </th>
                )}
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {items.map((document) => (
                <DocumentRow
                  key={document.id}
                  document={document}
                  canDelete={canWrite}
                  onDelete={() => {
                    remove.reset();
                    setToDelete(document);
                  }}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}

      {documents.hasNextPage && (
        <div className="mt-4 flex justify-center">
          <Button
            variant="secondary"
            onClick={() => void documents.fetchNextPage()}
            disabled={documents.isFetchingNextPage}
          >
            {documents.isFetchingNextPage && <Spinner className="size-3.5" />}
            Show more
          </Button>
        </div>
      )}

      <ConfirmDialog
        open={toDelete !== null}
        title="Delete this document?"
        confirmLabel="Delete"
        busy={remove.isPending}
        onCancel={() => setToDelete(null)}
        onConfirm={() => toDelete && remove.mutate(toDelete)}
      >
        <p>
          <span className="font-medium text-ink">{toDelete?.title}</span> and its passages will be
          removed. Atlas will no longer answer from it. This cannot be undone.
        </p>
        {remove.isError && <ErrorNotice error={remove.error} className="mt-3" />}
      </ConfirmDialog>
    </Page>
  );
}
