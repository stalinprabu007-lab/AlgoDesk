import React, { useEffect, useState } from 'react';
import { Pause, Play, Download, Search } from 'lucide-react';
import { apiRequest } from '../api/client';
import { LogEntry } from '../types/trading';

export const LogsPage: React.FC = () => {
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [sources, setSources] = useState<string[]>([]);
  const [levelFilter, setLevelFilter] = useState<string>('ALL');
  const [sourceFilter, setSourceFilter] = useState<string>('ALL');
  const [search, setSearch] = useState<string>('');
  const [paused, setPaused] = useState<boolean>(false);

  const fetchLogs = async () => {
    const params = new URLSearchParams({
      level: levelFilter,
      source: sourceFilter,
      q: search,
    });
    const res = await apiRequest<{ logs: LogEntry[]; counts: Record<string, number>; sources: string[] }>(
      `/api/logs?${params.toString()}`
    );
    setLogs(res.logs);
    setCounts(res.counts);
    setSources(res.sources);
  };

  useEffect(() => {
    fetchLogs();
  }, [levelFilter, sourceFilter, search]);

  useEffect(() => {
    if (paused) return;
    const timer = setInterval(fetchLogs, 6000);
    return () => clearInterval(timer);
  }, [paused, levelFilter, sourceFilter, search]);

  const handleExport = () => {
    const text = logs
      .map((l) => `${l.timestamp_ist} [${l.level}] [${l.source}] ${l.message}`)
      .join('\n');
    const blob = new Blob([text], { type: 'text/plain;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `algodesk_logs_${new Date().toISOString().slice(0, 10)}.log`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const levels = ['ALL', 'INFO', 'SIGNAL', 'ORDER', 'EXIT', 'WARN', 'ERROR'] as const;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-white">Logs</h1>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            Every broker handshake, signal, order, exit, and risk warning — newest first.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setPaused((p) => !p)}
            className="flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white/85 px-3 py-2 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 whitespace-nowrap shrink-0 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:shadow-none dark:hover:border-violet-400/35 dark:hover:text-white"
          >
            {paused ? <Play className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-300" /> : <Pause className="h-3.5 w-3.5 text-violet-600 dark:text-violet-300" />}
            <span>{paused ? 'Resume stream' : 'Pause stream'}</span>
          </button>
          <button
            type="button"
            onClick={handleExport}
            className="flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white/85 px-3 py-2 text-xs font-medium text-slate-700 shadow-xs hover:border-violet-500/45 hover:text-slate-900 whitespace-nowrap shrink-0 dark:border-violet-300/20 dark:bg-[#141022]/75 dark:text-slate-200 dark:shadow-none dark:hover:border-violet-400/35 dark:hover:text-white"
          >
            <Download className="h-3.5 w-3.5" />
            <span>Export</span>
          </button>
        </div>
      </div>

      {/* Filters */}
      <div className="glass-panel flex flex-wrap items-center justify-between gap-3 rounded-xl p-3">
        <div className="flex flex-wrap items-center gap-1.5">
          {levels.map((lvl) => (
            <button
              key={lvl}
              type="button"
              onClick={() => setLevelFilter(lvl)}
              className={`rounded-md px-2.5 py-1.5 font-mono text-xs font-medium transition-colors whitespace-nowrap shrink-0 ${
                levelFilter === lvl
                  ? 'border border-violet-500/40 bg-violet-500/12 text-violet-700 dark:border-violet-400/35 dark:bg-violet-400/15 dark:text-violet-200'
                  : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
              }`}
            >
              {lvl}{' '}
              {lvl !== 'ALL' && (
                <span className="ml-1 text-slate-500 dark:text-slate-400">{counts[lvl] ?? 0}</span>
              )}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Filter logs by source"
            value={sourceFilter}
            onChange={(e) => setSourceFilter(e.target.value)}
            className="glass-input rounded-lg px-3 py-1.5 text-xs text-slate-800 dark:text-slate-200"
          >
            <option value="ALL" className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">All sources</option>
            {sources.map((src) => (
              <option key={src} value={src} className="bg-white text-slate-900 dark:bg-[#141022] dark:text-white">
                {src}
              </option>
            ))}
          </select>

          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400 dark:text-slate-500" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search logs…"
              className="glass-input w-52 rounded-lg py-1.5 pl-8 pr-3 text-xs text-slate-900 placeholder:text-slate-400 dark:text-white dark:placeholder:text-slate-500"
            />
          </div>
        </div>
      </div>

      {/* Console Log Stream */}
      <div className="glass-panel rounded-xl">
        <div className="flex items-center justify-between border-b border-violet-500/15 px-4 py-2.5 font-mono text-[11px] text-slate-500 dark:border-violet-300/15 dark:text-slate-400">
          <span>{paused ? 'paused' : 'streaming'} · {logs.length} lines</span>
          <span>IST</span>
        </div>
        <div className="max-h-[580px] divide-y divide-violet-500/10 overflow-y-auto px-4 py-2 font-mono text-xs dark:divide-violet-300/10">
          {logs.length === 0 ? (
            <div className="py-10 text-center text-slate-500">No log entries match your current filter.</div>
          ) : (
            logs.map((log) => (
              <div key={log.id} className="flex flex-col gap-1 py-2.5 leading-relaxed sm:flex-row sm:items-start sm:gap-3 sm:py-2">
                <div className="flex shrink-0 items-center gap-2.5">
                  <span className="text-slate-500 tabular-nums">{log.timestamp_ist}</span>
                  <span
                    className={`w-13 font-semibold ${
                      log.level === 'EXIT'
                        ? 'text-emerald-600 dark:text-emerald-300'
                        : log.level === 'ORDER'
                        ? 'text-fuchsia-600 dark:text-fuchsia-300'
                        : log.level === 'SIGNAL'
                        ? 'text-violet-600 dark:text-violet-300'
                        : log.level === 'ERROR'
                        ? 'text-rose-600 dark:text-rose-400'
                        : log.level === 'WARN'
                        ? 'text-amber-600 dark:text-amber-300'
                        : 'text-slate-500 dark:text-slate-400'
                    }`}
                  >
                    {log.level}
                  </span>
                  <span className="text-slate-500">[{log.source}]</span>
                </div>
                <span className="break-words text-slate-800 dark:text-slate-200">{log.message}</span>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
};
