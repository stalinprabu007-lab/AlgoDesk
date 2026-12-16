import test from 'node:test';
import assert from 'node:assert/strict';
import {
  formatScheduleScope,
  isValidIstTime,
  SCHEDULE_WEEKDAYS,
  sortWeekdays,
  validateScheduleForm,
} from './scheduleHelpers.ts';
import { StrategyRecord } from '../types/trading.ts';

const SAMPLE_STRATEGIES: StrategyRecord[] = [
  {
    id: 1,
    slug: 'orb_30m',
    name: 'ORB_30M',
    index_symbol: 'NIFTY',
    filename: 'orb_30m.py',
    description: 'ORB 30M',
    mode: 'PAUSED',
    lots: 2,
    target_pct: 20,
    sl_pct: 10,
    timeframe: '5m',
    code_text: '',
  },
  {
    id: 2,
    slug: 'nifty_breakout_bot',
    name: 'NIFTY Breakout Bot',
    index_symbol: 'NIFTY',
    filename: 'nifty_breakout_bot.py',
    description: '09:30 ORB Breakout',
    mode: 'PAUSED',
    lots: 2,
    target_pct: 20,
    sl_pct: 10,
    timeframe: '5m',
    code_text: '',
  },
];

test('sortWeekdays maintains canonical MON..SUN order and deduplicates', () => {
  assert.deepEqual(sortWeekdays(['FRI', 'MON', 'WED', 'MON']), ['MON', 'WED', 'FRI']);
  assert.equal(SCHEDULE_WEEKDAYS.length, 7);
});

test('isValidIstTime validates HH:MM 24h strings strictly', () => {
  assert.equal(isValidIstTime('09:10'), true);
  assert.equal(isValidIstTime('23:59'), true);
  assert.equal(isValidIstTime('00:00'), true);
  assert.equal(isValidIstTime('24:00'), false);
  assert.equal(isValidIstTime('9:10'), false);
  assert.equal(isValidIstTime('09:65'), false);
});

test('validateScheduleForm catches blank name, bad time, and empty weekdays', () => {
  assert.notEqual(
    validateScheduleForm({
      name: '  ',
      time_hhmm: '09:10',
      weekdays: ['MON'],
      deploy_mode: 'PAPER',
      strategy_slugs: [],
    }),
    ''
  );
  assert.notEqual(
    validateScheduleForm({
      name: 'Morning Run',
      time_hhmm: '99:10',
      weekdays: ['MON'],
      deploy_mode: 'PAPER',
      strategy_slugs: [],
    }),
    ''
  );
  assert.notEqual(
    validateScheduleForm({
      name: 'Morning Run',
      time_hhmm: '09:10',
      weekdays: [],
      deploy_mode: 'PAPER',
      strategy_slugs: [],
    }),
    ''
  );
  assert.equal(
    validateScheduleForm({
      name: 'Morning Run',
      time_hhmm: '09:10',
      weekdays: ['MON', 'TUE'],
      deploy_mode: 'PAPER',
      strategy_slugs: ['orb_30m'],
    }),
    ''
  );
});

test('formatScheduleScope produces concise terminal scope summary', () => {
  assert.equal(
    formatScheduleScope(
      {
        auto_daily_login: true,
        deploy_mode: 'PAPER',
        strategy_slugs: [],
        enable_auto_engine: true,
      },
      SAMPLE_STRATEGIES
    ),
    '2-Step Gate Required · Deploy PAPER · All Strategies · Auto-Engine ON'
  );
  assert.equal(
    formatScheduleScope(
      {
        auto_daily_login: true,
        deploy_mode: 'LIVE',
        strategy_slugs: ['orb_30m'],
        enable_auto_engine: true,
      },
      SAMPLE_STRATEGIES
    ),
    '2-Step Gate Required · Deploy LIVE · ORB_30M · Auto-Engine ON'
  );
  assert.equal(
    formatScheduleScope(
      {
        auto_daily_login: true,
        deploy_mode: 'LIVE_PAPER',
        strategy_slugs: ['orb_30m'],
        enable_auto_engine: true,
      },
      SAMPLE_STRATEGIES
    ),
    '2-Step Gate Required · Deploy LIVE + PAPER · ORB_30M · Auto-Engine ON'
  );
  assert.equal(
    formatScheduleScope(
      {
        auto_daily_login: true,
        deploy_mode: 'LOGIN_ONLY',
        strategy_slugs: [],
        enable_auto_engine: false,
      },
      SAMPLE_STRATEGIES
    ),
    '2-Step Gate Required · Login Only'
  );
});
