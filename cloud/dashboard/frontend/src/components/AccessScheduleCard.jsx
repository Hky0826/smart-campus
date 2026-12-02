import { useEffect, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { CalendarClock, Plus, Save, X } from 'lucide-react';
import { cloudApi } from '../lib/cloudApi';
import { useToast } from '../providers/ToastProvider';
import { StatusBadge } from './ui/StatusBadge';

const WEEKDAYS = [
  { id: 0, label: 'Mon' },
  { id: 1, label: 'Tue' },
  { id: 2, label: 'Wed' },
  { id: 3, label: 'Thu' },
  { id: 4, label: 'Fri' },
  { id: 5, label: 'Sat' },
  { id: 6, label: 'Sun' },
];

const TIMEZONES = [
  'Asia/Kuala_Lumpur',
  'Asia/Singapore',
  'Asia/Bangkok',
  'Asia/Jakarta',
  'Asia/Tokyo',
  'UTC',
];

export function AccessScheduleCard({ deviceId, roles = [] }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [saving, setSaving] = useState(false);
  const [newHoliday, setNewHoliday] = useState('');
  const [schedule, setSchedule] = useState({
    schedule_enabled: false,
    schedule_timezone: 'Asia/Kuala_Lumpur',
    schedule_days: [0, 1, 2, 3, 4],
    schedule_start_time: '08:00',
    schedule_end_time: '18:00',
    schedule_holidays: [],
    schedule_exempt_role_ids: [1],
  });

  const { data: fullConfig, isLoading } = useQuery({
    queryKey: ['device-access-config', deviceId],
    queryFn: () => cloudApi.get(`/api/infra/devices/${deviceId}/access-config`),
  });

  useEffect(() => {
    if (fullConfig) {
      setSchedule({
        schedule_enabled: Boolean(fullConfig.schedule_enabled),
        schedule_timezone: fullConfig.schedule_timezone || 'Asia/Kuala_Lumpur',
        schedule_days: Array.isArray(fullConfig.schedule_days) ? fullConfig.schedule_days : [0, 1, 2, 3, 4],
        schedule_start_time: fullConfig.schedule_start_time || '08:00',
        schedule_end_time: fullConfig.schedule_end_time || '18:00',
        schedule_holidays: Array.isArray(fullConfig.schedule_holidays) ? fullConfig.schedule_holidays : [],
        schedule_exempt_role_ids: Array.isArray(fullConfig.schedule_exempt_role_ids)
          ? fullConfig.schedule_exempt_role_ids
          : [1],
      });
    }
  }, [fullConfig]);

  const toggleDay = (dayId) => {
    setSchedule((prev) => {
      const exists = prev.schedule_days.includes(dayId);
      const next = exists
        ? prev.schedule_days.filter((d) => d !== dayId)
        : [...prev.schedule_days, dayId].sort((a, b) => a - b);
      return { ...prev, schedule_days: next };
    });
  };

  const toggleExemptRole = (roleId) => {
    setSchedule((prev) => {
      const exists = prev.schedule_exempt_role_ids.includes(roleId);
      const next = exists
        ? prev.schedule_exempt_role_ids.filter((r) => r !== roleId)
        : [...prev.schedule_exempt_role_ids, roleId];
      return { ...prev, schedule_exempt_role_ids: next };
    });
  };

  const addHoliday = () => {
    const trimmed = newHoliday.trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) {
      toast.error('Select a valid holiday date (YYYY-MM-DD).');
      return;
    }
    setSchedule((prev) => ({
      ...prev,
      schedule_holidays: Array.from(new Set([...prev.schedule_holidays, trimmed])).sort(),
    }));
    setNewHoliday('');
  };

  const removeHoliday = (dateStr) => {
    setSchedule((prev) => ({
      ...prev,
      schedule_holidays: prev.schedule_holidays.filter((d) => d !== dateStr),
    }));
  };

  const handleSave = async (e) => {
    e.preventDefault();
    setSaving(true);
    try {
      const merged = { ...(fullConfig || {}), ...schedule };
      const res = await cloudApi.put(`/api/infra/devices/${deviceId}/access-config`, merged);
      toast.success(
        res.pushed_over_ws
          ? 'Access schedule saved and pushed live to the door.'
          : 'Access schedule saved; door will apply it on next sync.'
      );
      queryClient.invalidateQueries({ queryKey: ['device-access-config', deviceId] });
    } catch (err) {
      toast.error(err.message || 'Failed to save access schedule.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <form
      onSubmit={handleSave}
      className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 space-y-5"
    >
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div className="p-2 rounded-xl bg-amber-50 dark:bg-amber-500/15 text-amber-600 dark:text-amber-400">
            <CalendarClock className="w-4 h-4" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">Access Schedule & Holidays</h2>
              <StatusBadge variant={schedule.schedule_enabled ? 'info' : 'neutral'} dot>
                {schedule.schedule_enabled ? 'Scheduled' : '24/7 Access'}
              </StatusBadge>
            </div>
            <p className="text-xs text-slate-500">
              Restrict door access to specific days/hours and block holidays offline at the edge.
            </p>
          </div>
        </div>

        <button
          type="submit"
          disabled={saving || isLoading}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white disabled:opacity-50"
        >
          <Save className="w-3.5 h-3.5" /> {saving ? 'Saving...' : 'Save Schedule'}
        </button>
      </div>

      <label className="flex items-center justify-between gap-3 p-3 rounded-xl border border-slate-200 dark:border-slate-800 cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/40">
        <div>
          <div className="text-xs font-bold text-slate-800 dark:text-slate-100">Enable Time-Based Access Schedule</div>
          <div className="text-[11px] text-slate-500 mt-0.5">
            When disabled, authorized users may enter 24/7 (subject to visitor windows and lockdown mode).
          </div>
        </div>
        <input
          type="checkbox"
          checked={schedule.schedule_enabled}
          onChange={(e) => setSchedule((prev) => ({ ...prev, schedule_enabled: e.target.checked }))}
          className="w-4 h-4 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500 shrink-0"
        />
      </label>

      {schedule.schedule_enabled && (
        <div className="space-y-5 pt-1">
          <div className="space-y-2">
            <span className="text-xs font-semibold text-slate-700 dark:text-slate-200">Allowed Days</span>
            <div className="flex flex-wrap gap-2">
              {WEEKDAYS.map((day) => {
                const active = schedule.schedule_days.includes(day.id);
                return (
                  <button
                    key={day.id}
                    type="button"
                    onClick={() => toggleDay(day.id)}
                    className={`px-3 py-1.5 rounded-xl text-xs font-bold border transition ${
                      active
                        ? 'border-indigo-500 bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300'
                        : 'border-slate-200 dark:border-slate-700 text-slate-500 hover:bg-slate-50 dark:hover:bg-slate-800'
                    }`}
                  >
                    {day.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            <label className="block space-y-1">
              <span className="text-xs font-semibold text-slate-700 dark:text-slate-200">Start Time</span>
              <input
                type="time"
                value={schedule.schedule_start_time}
                onChange={(e) => setSchedule((prev) => ({ ...prev, schedule_start_time: e.target.value }))}
                className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm font-mono"
              />
            </label>
            <label className="block space-y-1">
              <span className="text-xs font-semibold text-slate-700 dark:text-slate-200">End Time</span>
              <input
                type="time"
                value={schedule.schedule_end_time}
                onChange={(e) => setSchedule((prev) => ({ ...prev, schedule_end_time: e.target.value }))}
                className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm font-mono"
              />
            </label>
            <label className="block space-y-1">
              <span className="text-xs font-semibold text-slate-700 dark:text-slate-200">Timezone</span>
              <select
                value={schedule.schedule_timezone}
                onChange={(e) => setSchedule((prev) => ({ ...prev, schedule_timezone: e.target.value }))}
                className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm"
              >
                {TIMEZONES.map((tz) => (
                  <option key={tz} value={tz}>
                    {tz}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {roles.length > 0 && (
            <div className="space-y-2">
              <span className="text-xs font-semibold text-slate-700 dark:text-slate-200">
                24/7 Exempt Roles (Bypass Schedule & Holidays)
              </span>
              <div className="flex flex-wrap gap-2">
                {roles.map((r) => {
                  const checked = schedule.schedule_exempt_role_ids.includes(r.role_id);
                  return (
                    <label
                      key={r.role_id}
                      className="inline-flex items-center gap-2 px-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-700 text-xs font-semibold cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800"
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleExemptRole(r.role_id)}
                        className="w-3.5 h-3.5 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                      />
                      {r.role_name}
                    </label>
                  );
                })}
              </div>
            </div>
          )}

          <div className="space-y-2">
            <span className="text-xs font-semibold text-slate-700 dark:text-slate-200">Holiday Closure Dates</span>
            <div className="flex items-center gap-2 max-w-sm">
              <input
                type="date"
                value={newHoliday}
                onChange={(e) => setNewHoliday(e.target.value)}
                className="flex-1 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-1.5 text-sm font-mono"
              />
              <button
                type="button"
                onClick={addHoliday}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl text-xs font-bold border border-slate-200 dark:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800"
              >
                <Plus className="w-3.5 h-3.5" /> Add
              </button>
            </div>
            {schedule.schedule_holidays.length > 0 && (
              <div className="flex flex-wrap gap-1.5 pt-1">
                {schedule.schedule_holidays.map((dateStr) => (
                  <span
                    key={dateStr}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-mono bg-amber-50 dark:bg-amber-500/15 text-amber-800 dark:text-amber-300 border border-amber-200 dark:border-amber-500/30"
                  >
                    {dateStr}
                    <button
                      type="button"
                      onClick={() => removeHoliday(dateStr)}
                      className="hover:text-red-600"
                      title="Remove holiday"
                    >
                      <X className="w-3 h-3" />
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </form>
  );
}
