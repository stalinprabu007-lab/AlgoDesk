import { ScheduleRecord, ScheduleWeekday, StrategyRecord } from '../types/trading';

export const SCHEDULE_WEEKDAYS: ScheduleWeekday[] = [
  'MON',
  'TUE',
  'WED',
  'THU',
  'FRI',
  'SAT',
  'SUN',
];

export const WEEKDAY_PRESETS: Array<{ label: string; days: ScheduleWeekday[] }> = [
  { label: 'Mon–Fri', days: ['MON', 'TUE', 'WED', 'THU', 'FRI'] },
  { label: 'Every day', days: ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'] },
];

export function sortWeekdays(days: ScheduleWeekday[]): ScheduleWeekday[] {
  const seen = new Set(days);
  return SCHEDULE_WEEKDAYS.filter((d) => seen.has(d));
}

export function isValidIstTime(hhmm: string): boolean {
  const m = /^(\d{2}):(\d{2})$/.exec(hhmm.trim());
  if (!m) return false;
  const hh = Number(m[1]);
  const mm = Number(m[2]);
  return hh >= 0 && hh <= 23 && mm >= 0 && mm <= 59;
}

export function validateScheduleForm(input: {
  name: string;
  time_hhmm: string;
  weekdays: ScheduleWeekday[];
  deploy_mode: string;
  strategy_slugs: string[];
}): string {
  if (!input.name.trim()) {
    return 'Enter a schedule name.';
  }
  if (!isValidIstTime(input.time_hhmm)) {
    return 'Time must be in 24-hour HH:MM format (e.g. 09:10).';
  }
  if (input.weekdays.length === 0) {
    return 'Pick at least one weekday.';
  }
  if (
    input.deploy_mode !== 'LOGIN_ONLY' &&
    input.strategy_slugs.length > 0 &&
    !Array.isArray(input.strategy_slugs)
  ) {
    return 'Select at least one strategy or choose All Strategies.';
  }
  return '';
}

export function formatScheduleScope(
  schedule: Pick<
    ScheduleRecord,
    'auto_daily_login' | 'deploy_mode' | 'strategy_slugs' | 'enable_auto_engine'
  >,
  strategies: StrategyRecord[]
): string {
  const parts: string[] = [];
  parts.push(schedule.auto_daily_login ? '2-Step Gate Required' : 'Manual 2-Step Check');

  if (schedule.deploy_mode === 'LOGIN_ONLY') {
    parts.push('Login Only');
  } else {
    const modeLabel =
      schedule.deploy_mode === 'LIVE_PAPER'
        ? 'Deploy LIVE + PAPER'
        : schedule.deploy_mode === 'LIVE'
        ? 'Deploy LIVE'
        : 'Deploy PAPER';
    parts.push(modeLabel);

    if (schedule.strategy_slugs.length === 0) {
      parts.push('All Strategies');
    } else if (schedule.strategy_slugs.length === 1) {
      const match = strategies.find((s) => s.slug === schedule.strategy_slugs[0]);
      parts.push(match ? match.name : schedule.strategy_slugs[0]);
    } else {
      parts.push(`${schedule.strategy_slugs.length} Strategies`);
    }

    if (schedule.enable_auto_engine) {
      parts.push('Auto-Engine ON');
    }
  }

  return parts.join(' · ');
}
