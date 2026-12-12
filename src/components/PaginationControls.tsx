import React from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';

interface PaginationControlsProps {
  page: number;
  totalPages: number;
  pageSize: number;
  totalItems: number;
  startDisplay: number;
  endDisplay: number;
  pageSizeOptions?: number[];
  onPageChange: (nextPage: number) => void;
  onPageSizeChange: (nextSize: number) => void;
  itemLabel?: string;
}

export const PaginationControls: React.FC<PaginationControlsProps> = ({
  page,
  totalPages,
  pageSize,
  totalItems,
  startDisplay,
  endDisplay,
  pageSizeOptions = [10, 20, 50, 100],
  onPageChange,
  onPageSizeChange,
  itemLabel = 'trades',
}) => {
  if (totalItems === 0) return null;

  return (
    <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-violet-500/15 pt-3 font-mono text-[11px] dark:border-violet-300/15">
      <div className="text-slate-500 dark:text-slate-400 tabular-nums">
        Showing <span className="font-semibold text-slate-800 dark:text-slate-200">{startDisplay}–{endDisplay}</span> of{' '}
        <span className="font-semibold text-slate-800 dark:text-slate-200">{totalItems}</span> {itemLabel}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1.5 text-slate-500 dark:text-slate-400">
          <span>Rows</span>
          <select
            aria-label={`Rows per page for ${itemLabel}`}
            value={pageSize}
            onChange={(e) => onPageSizeChange(Number(e.target.value))}
            className="glass-input rounded-md px-2 py-1 text-[11px] font-medium text-slate-900 dark:text-white"
          >
            {pageSizeOptions.map((opt) => (
              <option key={opt} value={opt} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">
                {opt} / page
              </option>
            ))}
          </select>
        </label>

        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => onPageChange(Math.max(1, page - 1))}
            disabled={page <= 1}
            aria-label="Previous page"
            className="inline-flex items-center gap-1 rounded-md border border-violet-300/70 bg-white/85 px-2.5 py-1 text-[11px] font-medium text-slate-700 transition-colors hover:border-violet-500/50 hover:text-violet-700 disabled:cursor-not-allowed disabled:opacity-40 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:hover:border-violet-400/45 dark:hover:text-violet-200"
          >
            <ChevronLeft className="h-3.5 w-3.5" />
            <span>Prev</span>
          </button>

          <select
            aria-label={`Select page for ${itemLabel}`}
            value={page}
            onChange={(e) => onPageChange(Number(e.target.value))}
            className="glass-input rounded-md px-2 py-1 text-[11px] font-semibold text-slate-900 dark:text-white"
          >
            {Array.from({ length: totalPages }, (_, idx) => idx + 1).map((pNum) => (
              <option key={pNum} value={pNum} className="bg-white text-[#18132B] dark:bg-[#141022] dark:text-white">
                Page {pNum} / {totalPages}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={() => onPageChange(Math.min(totalPages, page + 1))}
            disabled={page >= totalPages}
            aria-label="Next page"
            className="inline-flex items-center gap-1 rounded-md border border-violet-300/70 bg-white/85 px-2.5 py-1 text-[11px] font-medium text-slate-700 transition-colors hover:border-violet-500/50 hover:text-violet-700 disabled:cursor-not-allowed disabled:opacity-40 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:hover:border-violet-400/45 dark:hover:text-violet-200"
          >
            <span>Next</span>
            <ChevronRight className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
    </div>
  );
};
