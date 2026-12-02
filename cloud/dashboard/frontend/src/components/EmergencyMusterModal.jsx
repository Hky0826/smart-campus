import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Building2, Download, Users, X } from 'lucide-react';
import { cloudApi, formatRelativeTime } from '../lib/cloudApi';

export function EmergencyMusterModal({ open, onClose }) {
  const [sinceHours, setSinceHours] = useState(12);

  const { data, isLoading, refetch, isFetching } = useQuery({
    queryKey: ['emergency-muster', sinceHours],
    queryFn: () => cloudApi.get('/api/infra/emergency/muster', { since_hours: sinceHours }),
    enabled: open,
  });

  if (!open) return null;

  const occupants = data?.occupants || [];
  const byBuilding = data?.by_building || [];
  const csvUrl = `/api/infra/emergency/muster?since_hours=${sinceHours}&format=csv`;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 backdrop-blur-sm p-4">
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl shadow-2xl w-full max-w-4xl max-h-[85vh] flex flex-col overflow-hidden">
        <div className="flex items-center justify-between gap-3 px-6 py-4 border-b border-slate-200 dark:border-slate-800">
          <div className="flex items-center gap-2.5">
            <div className="p-2 rounded-xl bg-indigo-50 dark:bg-indigo-500/15 text-indigo-600 dark:text-indigo-400">
              <Users className="w-4 h-4" />
            </div>
            <div>
              <h2 className="text-base font-extrabold text-slate-900 dark:text-slate-100">
                Emergency Muster Roll-Call
              </h2>
              <p className="text-xs text-slate-500">
                Active occupants last detected on campus within the selected window.
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <select
              value={sinceHours}
              onChange={(e) => setSinceHours(parseInt(e.target.value, 10))}
              className="rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 px-2.5 py-1.5 text-xs font-semibold"
            >
              <option value={4}>Last 4 hours</option>
              <option value={12}>Last 12 hours</option>
              <option value={24}>Last 24 hours</option>
              <option value={72}>Last 72 hours</option>
            </select>
            <button
              type="button"
              onClick={() => refetch()}
              disabled={isFetching}
              className="px-3 py-1.5 rounded-xl text-xs font-bold border border-slate-200 dark:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800"
            >
              {isFetching ? 'Refreshing...' : 'Refresh'}
            </button>
            <a
              href={csvUrl}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white"
            >
              <Download className="w-3.5 h-3.5" /> Export CSV
            </a>
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-xl text-slate-400 hover:text-slate-600 hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        <div className="p-6 overflow-y-auto space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-extrabold bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300">
              <Users className="w-3.5 h-3.5" /> Total Present: {data?.total_present ?? 0}
            </span>
            {byBuilding.map((b) => (
              <span
                key={b.building_name}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-semibold bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-200"
              >
                <Building2 className="w-3.5 h-3.5 text-slate-400" />
                {b.building_name}: {b.count}
              </span>
            ))}
          </div>

          {isLoading ? (
            <div className="py-12 text-center text-sm text-slate-500">Loading campus muster list...</div>
          ) : occupants.length === 0 ? (
            <div className="py-12 text-center text-sm text-slate-500">
              No active occupants recorded within the last {sinceHours} hours.
            </div>
          ) : (
            <div className="border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden">
              <table className="w-full text-left text-xs">
                <thead className="bg-slate-50 dark:bg-slate-800/60 text-slate-500 uppercase font-bold">
                  <tr>
                    <th className="px-4 py-2.5">Name</th>
                    <th className="px-4 py-2.5">Roles</th>
                    <th className="px-4 py-2.5">Building / Floor</th>
                    <th className="px-4 py-2.5">Last Location</th>
                    <th className="px-4 py-2.5">Last Seen</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
                  {occupants.map((o) => (
                    <tr key={o.user_id} className="hover:bg-slate-50 dark:hover:bg-slate-800/40">
                      <td className="px-4 py-2.5">
                        <div className="font-bold text-slate-900 dark:text-slate-100">{o.full_name}</div>
                        <div className="text-[11px] font-mono text-slate-500">{o.email}</div>
                      </td>
                      <td className="px-4 py-2.5 text-slate-600 dark:text-slate-300">
                        {(o.roles || []).join(', ') || '—'}
                      </td>
                      <td className="px-4 py-2.5 text-slate-700 dark:text-slate-200">
                        {o.building_name}
                        {o.floor_level != null ? ` · F${o.floor_level}` : ''}
                      </td>
                      <td className="px-4 py-2.5 font-semibold text-slate-800 dark:text-slate-100">
                        {o.room_label || '—'}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-slate-500 whitespace-nowrap">
                        {formatRelativeTime(o.last_seen)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
