import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { DoorOpen, Lock, ShieldAlert, Siren, Unlock } from 'lucide-react';
import { cloudApi } from '../lib/cloudApi';
import { useToast } from '../providers/ToastProvider';
import { StatusBadge } from './ui/StatusBadge';
import { ConfirmDialog } from './ui/ConfirmDialog';

const MODE_META = {
  NORMAL: { label: 'Normal', variant: 'success', desc: 'Standard biometric access control' },
  HOLD_OPEN: { label: 'Hold Open', variant: 'info', desc: 'Door continuously unlocked' },
  LOCKDOWN: { label: 'Lockdown', variant: 'danger', desc: 'All local unlocks blocked' },
  EVACUATION_UNLOCK: { label: 'Evacuation Unlock', variant: 'warning', desc: 'Emergency all-open override' },
};

export function DoorControlCard({ deviceId, wsConnected }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [busyAction, setBusyAction] = useState('');
  const [pendingMode, setPendingMode] = useState(null);

  const { data: cfg } = useQuery({
    queryKey: ['device-access-config', deviceId],
    queryFn: () => cloudApi.get(`/api/infra/devices/${deviceId}/access-config`),
  });

  const currentMode = cfg?.door_mode || 'NORMAL';
  const meta = MODE_META[currentMode] || MODE_META.NORMAL;

  const handleRemoteUnlock = async () => {
    setBusyAction('unlock');
    try {
      await cloudApi.post(`/api/infra/devices/${deviceId}/remote-unlock`, {
        duration_seconds: cfg?.door_unlock_duration_seconds || 5.0,
        reason: 'dashboard_buzz_in',
      });
      toast.success('Remote unlock command delivered to door controller.');
    } catch (err) {
      toast.error(err.message || 'Remote unlock failed.');
    } finally {
      setBusyAction('');
    }
  };

  const applyDoorMode = async (mode) => {
    setBusyAction(mode);
    try {
      const res = await cloudApi.put(`/api/infra/devices/${deviceId}/door-mode`, {
        mode,
        reason: `dashboard_mode_${mode.toLowerCase()}`,
      });
      toast.success(
        res.pushed_over_ws
          ? `Door mode set to ${MODE_META[mode]?.label || mode} (pushed live).`
          : `Door mode saved as ${MODE_META[mode]?.label || mode}; will apply when device reconnects.`
      );
      queryClient.invalidateQueries({ queryKey: ['device-access-config', deviceId] });
      queryClient.invalidateQueries({ queryKey: ['device-detail', deviceId] });
    } catch (err) {
      toast.error(err.message || 'Failed to update door mode.');
    } finally {
      setBusyAction('');
      setPendingMode(null);
    }
  };

  const requestMode = (mode) => {
    if (mode === 'LOCKDOWN' || mode === 'EVACUATION_UNLOCK') {
      setPendingMode(mode);
    } else {
      applyDoorMode(mode);
    }
  };

  return (
    <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 space-y-4">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div className="p-2 rounded-xl bg-emerald-50 dark:bg-emerald-500/15 text-emerald-600 dark:text-emerald-400">
            <DoorOpen className="w-4 h-4" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">Remote Door Control</h2>
              <StatusBadge variant={meta.variant} dot>
                {meta.label}
              </StatusBadge>
            </div>
            <p className="text-xs text-slate-500">{meta.desc}</p>
          </div>
        </div>

        <button
          type="button"
          onClick={handleRemoteUnlock}
          disabled={Boolean(busyAction) || currentMode === 'LOCKDOWN'}
          title={
            currentMode === 'LOCKDOWN'
              ? 'Clear Lockdown mode before buzzing open'
              : wsConnected
              ? 'Momentarily unlock this door'
              : 'Requires active WebSocket connection'
          }
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-emerald-600 hover:bg-emerald-700 text-white disabled:opacity-50"
        >
          <Unlock className="w-3.5 h-3.5" />
          {busyAction === 'unlock' ? 'Unlocking...' : 'Buzz Open (Momentary)'}
        </button>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
        <button
          type="button"
          onClick={() => requestMode('NORMAL')}
          disabled={Boolean(busyAction) || currentMode === 'NORMAL'}
          className={`flex items-center justify-center gap-1.5 px-3 py-2.5 rounded-xl text-xs font-bold border transition ${
            currentMode === 'NORMAL'
              ? 'border-emerald-500 bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
              : 'border-slate-200 dark:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200'
          }`}
        >
          <Lock className="w-3.5 h-3.5" /> Normal
        </button>

        <button
          type="button"
          onClick={() => requestMode('HOLD_OPEN')}
          disabled={Boolean(busyAction) || currentMode === 'HOLD_OPEN'}
          className={`flex items-center justify-center gap-1.5 px-3 py-2.5 rounded-xl text-xs font-bold border transition ${
            currentMode === 'HOLD_OPEN'
              ? 'border-indigo-500 bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300'
              : 'border-slate-200 dark:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200'
          }`}
        >
          <DoorOpen className="w-3.5 h-3.5" /> Hold Open
        </button>

        <button
          type="button"
          onClick={() => requestMode('LOCKDOWN')}
          disabled={Boolean(busyAction) || currentMode === 'LOCKDOWN'}
          className={`flex items-center justify-center gap-1.5 px-3 py-2.5 rounded-xl text-xs font-bold border transition ${
            currentMode === 'LOCKDOWN'
              ? 'border-red-500 bg-red-50 dark:bg-red-500/15 text-red-700 dark:text-red-300'
              : 'border-red-200 dark:border-red-500/30 hover:bg-red-50 dark:hover:bg-red-500/10 text-red-700 dark:text-red-300'
          }`}
        >
          <ShieldAlert className="w-3.5 h-3.5" /> Lockdown
        </button>

        <button
          type="button"
          onClick={() => requestMode('EVACUATION_UNLOCK')}
          disabled={Boolean(busyAction) || currentMode === 'EVACUATION_UNLOCK'}
          className={`flex items-center justify-center gap-1.5 px-3 py-2.5 rounded-xl text-xs font-bold border transition ${
            currentMode === 'EVACUATION_UNLOCK'
              ? 'border-amber-500 bg-amber-50 dark:bg-amber-500/15 text-amber-800 dark:text-amber-300'
              : 'border-amber-200 dark:border-amber-500/30 hover:bg-amber-50 dark:hover:bg-amber-500/10 text-amber-700 dark:text-amber-300'
          }`}
        >
          <Siren className="w-3.5 h-3.5" /> Evacuation
        </button>
      </div>

      <ConfirmDialog
        open={Boolean(pendingMode)}
        title={pendingMode === 'LOCKDOWN' ? 'Activate Door Lockdown?' : 'Activate Evacuation Unlock?'}
        description={
          pendingMode === 'LOCKDOWN'
            ? 'This immediately locks the door and blocks all biometric access until manually cleared.'
            : 'This immediately unlocks and holds the door open continuously for emergency evacuation.'
        }
        confirmLabel={pendingMode === 'LOCKDOWN' ? 'Lockdown Door' : 'Unlock for Evacuation'}
        variant="danger"
        onConfirm={() => pendingMode && applyDoorMode(pendingMode)}
        onCancel={() => setPendingMode(null)}
      />
    </div>
  );
}
