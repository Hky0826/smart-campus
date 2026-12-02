import { useQuery, useQueryClient } from '@tanstack/react-query';
import { BellRing, Check, ShieldAlert } from 'lucide-react';
import { cloudApi, formatRelativeTime } from '../lib/cloudApi';
import { useToast } from '../providers/ToastProvider';
import { StatusBadge } from './ui/StatusBadge';

const SEVERITY_VARIANT = {
  CRITICAL: 'danger',
  HIGH: 'warning',
  MEDIUM: 'info',
  INFO: 'neutral',
};

export function LiveSecurityAlertsCard() {
  const queryClient = useQueryClient();
  const toast = useToast();

  const { data } = useQuery({
    queryKey: ['live-security-alerts'],
    queryFn: () => cloudApi.get('/api/infra/security-alerts'),
    refetchInterval: 15_000,
  });

  const items = data?.items || [];
  if (items.length === 0) return null;

  const handleAck = async (alertId) => {
    try {
      await cloudApi.post(`/api/infra/security-alerts/${alertId}/ack`, {});
      queryClient.invalidateQueries({ queryKey: ['live-security-alerts'] });
    } catch (err) {
      toast.error(err.message || 'Failed to acknowledge alert.');
    }
  };

  return (
    <div className="bg-red-50/70 dark:bg-red-500/10 border border-red-200 dark:border-red-500/30 rounded-2xl p-5 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <div className="p-1.5 rounded-lg bg-red-100 dark:bg-red-500/20 text-red-700 dark:text-red-300">
            <BellRing className="w-4 h-4" />
          </div>
          <h2 className="text-sm font-extrabold text-red-900 dark:text-red-200">
            Active Security Alerts ({items.length})
          </h2>
        </div>
        <span className="text-[11px] font-semibold text-red-700/80 dark:text-red-300/80">
          Auto-refreshes every 15s
        </span>
      </div>

      <div className="space-y-2">
        {items.slice(0, 6).map((alert) => (
          <div
            key={alert.alert_id}
            className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 bg-white dark:bg-slate-900 border border-red-100 dark:border-red-500/20 rounded-xl px-4 py-3"
          >
            <div className="flex items-start gap-2.5">
              <ShieldAlert className="w-4 h-4 text-red-600 dark:text-red-400 mt-0.5 shrink-0" />
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <StatusBadge variant={SEVERITY_VARIANT[alert.severity] || 'warning'}>
                    {alert.severity}
                  </StatusBadge>
                  <span className="text-xs font-bold text-slate-900 dark:text-slate-100">{alert.title}</span>
                  <span className="text-[11px] font-mono text-slate-400">
                    {formatRelativeTime(alert.created_at)}
                  </span>
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">{alert.message}</p>
              </div>
            </div>

            <button
              type="button"
              onClick={() => handleAck(alert.alert_id)}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-bold border border-slate-200 dark:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200 shrink-0 self-end sm:self-center"
            >
              <Check className="w-3.5 h-3.5" /> Acknowledge
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
