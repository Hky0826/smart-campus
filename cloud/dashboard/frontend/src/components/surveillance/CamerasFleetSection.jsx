import {
  Cpu,
  Link2,
  Plus,
  QrCode,
  RefreshCw,
  Server,
  Trash2,
} from 'lucide-react';
import { StatusBadge } from '../ui/StatusBadge';
import { formatBytes } from './surveillanceUtils';

export function CamerasFleetSection({
  handleIssueCamPairingCode,
  handlePurgeClips,
  loadingStorage,
  navigate,
  openProvisionModal,
  purgeResult,
  purging,
  refetchCameras,
  refetchStorage,
  setActiveTab,
  setCreateCamOpen,
  setDeleteCamTarget,
  setHistoryCameraId,
  storageStats,
  surveillanceCameras,
  surveillanceHubs = [],
}) {
  return (
        <div className="space-y-5">
          {/* Storage KPI Cards */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            <div className="p-5 rounded-2xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800">
              <div className="text-xs font-bold uppercase text-slate-500">Retention Window</div>
              <div className="text-2xl font-extrabold mt-1 text-indigo-600 dark:text-indigo-400">
                {storageStats?.retention_days ?? 90} Days
              </div>
              <div className="text-[11px] text-slate-400 mt-0.5">Continuous rolling footage</div>
            </div>
            <div className="p-5 rounded-2xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800">
              <div className="text-xs font-bold uppercase text-slate-500">Total Footage Stored</div>
              <div className="text-2xl font-extrabold mt-1 tabular-nums">
                {formatBytes(storageStats?.total_bytes ?? 0)}
              </div>
              <div className="text-[11px] text-slate-400 mt-0.5">
                {storageStats?.total_clips ?? 0} video segment{(storageStats?.total_clips ?? 0) === 1 ? '' : 's'}
              </div>
            </div>
            <div className="p-5 rounded-2xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800">
              <div className="text-xs font-bold uppercase text-slate-500">Bookmarked Evidence</div>
              <div className="text-2xl font-extrabold mt-1 text-amber-600 dark:text-amber-400 tabular-nums">
                {storageStats?.bookmarked_clips ?? 0}
              </div>
              <div className="text-[11px] text-slate-400 mt-0.5">Protected from auto-purge</div>
            </div>
            <div className="p-5 rounded-2xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800">
              <div className="text-xs font-bold uppercase text-slate-500">Eligible for Purge</div>
              <div className="text-2xl font-extrabold mt-1 text-red-600 dark:text-red-400 tabular-nums">
                {storageStats?.expired_unbookmarked_clips ?? 0}
              </div>
              <div className="text-[11px] text-slate-400 mt-0.5">Past 90-day expiry</div>
            </div>
          </div>

          {/* Retention Cleanup Actions */}
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
            <div>
              <h3 className="text-sm font-extrabold text-slate-900 dark:text-slate-100">
                90-Day Footage Retention Cleanup
              </h3>
              <p className="text-xs text-slate-500 mt-0.5">
                Removes expired, unbookmarked MP4 clips from disk while preserving all bookmarked evidence clips indefinitely.
              </p>
              {purgeResult && (
                <p className="text-xs font-semibold text-indigo-600 dark:text-indigo-400 mt-1.5">
                  {purgeResult.dry_run
                    ? `Dry run: ${purgeResult.eligible_count} expired clip(s) eligible (${formatBytes(purgeResult.reclaimed_bytes)} reclaimable).`
                    : `Purge complete: deleted ${purgeResult.deleted_count} clip(s), reclaimed ${formatBytes(purgeResult.reclaimed_bytes)}.`}
                </p>
              )}
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                disabled={purging}
                onClick={() => handlePurgeClips(true)}
                className="px-3.5 py-2 rounded-xl text-xs font-bold border border-slate-200 dark:border-slate-700 hover:border-indigo-400"
              >
                Dry-Run Check
              </button>
              <button
                type="button"
                disabled={purging || (storageStats?.expired_unbookmarked_clips ?? 0) === 0}
                onClick={() => handlePurgeClips(false)}
                className="px-3.5 py-2 rounded-xl text-xs font-bold bg-red-600 hover:bg-red-700 text-white disabled:opacity-40"
              >
                Purge Expired Clips
              </button>
            </div>
          </div>

          {/* Processing Hubs (1:N Central Processors) */}
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl overflow-hidden">
            <div className="px-5 py-3.5 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-extrabold text-slate-900 dark:text-slate-100 flex items-center gap-2">
                  <Server className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
                  Surveillance Processing Hubs ({surveillanceHubs.length})
                </h3>
                <p className="text-[11px] text-slate-500">
                  Central edge processors (1 processor → multiple IP/RTSP cameras). Pair each hub once, then attach sealed CCTV cameras to it.
                </p>
              </div>
              <button
                type="button"
                onClick={() => (openProvisionModal ? openProvisionModal('HUB') : setCreateCamOpen(true))}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold border border-indigo-200 dark:border-indigo-500/40 bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-500/25"
              >
                <Plus className="w-3.5 h-3.5" /> Add Processing Hub
              </button>
            </div>
            {surveillanceHubs.length === 0 ? (
              <div className="px-5 py-6 text-center text-xs text-slate-500">
                No central processing hubs configured yet. You can run standalone 1:1 cameras or add a Processing Hub to manage multiple RTSP/IP cameras on one processor.
              </div>
            ) : (
              <div className="divide-y divide-slate-100 dark:divide-slate-800">
                {surveillanceHubs.map((hub) => (
                  <div key={hub.device_id} className="px-5 py-3.5 flex flex-wrap items-center justify-between gap-3 hover:bg-slate-50/70 dark:hover:bg-slate-800/30">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="font-bold text-xs text-slate-900 dark:text-slate-100">{hub.device_name}</span>
                        <StatusBadge variant={hub.is_online ? 'success' : 'warning'} dot>
                          {hub.is_online ? 'Online' : 'Offline'}
                        </StatusBadge>
                        <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300">
                          {hub.managed_camera_count} Camera{hub.managed_camera_count === 1 ? '' : 's'}
                        </span>
                      </div>
                      <div className="font-mono text-[10px] text-slate-500 mt-0.5">
                        {hub.device_id}
                        {hub.building_name || hub.room_label
                          ? ` · ${hub.building_name || 'Campus'}${hub.room_label ? ` / ${hub.room_label}` : ''}`
                          : ''}
                      </div>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => (openProvisionModal ? openProvisionModal('HUB_CAMERA', hub.device_id) : setCreateCamOpen(true))}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-bold bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100"
                      >
                        <Plus className="w-3 h-3" /> Attach Camera
                      </button>
                      <button
                        type="button"
                        onClick={() => handleIssueCamPairingCode(hub)}
                        title="Pair Hub / Show QR Code"
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-bold bg-amber-500/15 text-amber-700 dark:text-amber-300 hover:bg-amber-500/25"
                      >
                        <QrCode className="w-3 h-3" /> Pair Hub
                      </button>
                      <button
                        type="button"
                        onClick={() => setDeleteCamTarget(hub)}
                        title="Remove hub"
                        className="p-1.5 rounded-lg text-slate-400 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-500/10"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Surveillance Cameras Fleet & Storage Table */}
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl overflow-hidden">
            <div className="px-5 py-3.5 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-extrabold text-slate-900 dark:text-slate-100">
                  Surveillance Cameras ({surveillanceCameras.length})
                </h3>
                <p className="text-[11px] text-slate-500">
                  Dedicated ceiling/corridor surveillance cameras. Manage door gates &amp; kiosks under{' '}
                  <button
                    type="button"
                    onClick={() => navigate('/dashboard/devices')}
                    className="font-bold text-indigo-600 dark:text-indigo-400 hover:underline"
                  >
                    Access Control → Edge Devices
                  </button>
                  .
                </p>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    refetchCameras();
                    refetchStorage();
                  }}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-700 text-xs font-bold text-slate-600 dark:text-slate-300 hover:border-indigo-400"
                >
                  <RefreshCw className="w-3.5 h-3.5" /> Refresh
                </button>
                <button
                  type="button"
                  onClick={() => setCreateCamOpen(true)}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white"
                >
                  <Plus className="w-3.5 h-3.5" /> Add Camera
                </button>
              </div>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs border-collapse">
                <thead className="bg-slate-50 dark:bg-slate-950/60 border-b border-slate-200 dark:border-slate-800 text-[11px] uppercase text-slate-500">
                  <tr>
                    <th className="py-3 px-4">Camera</th>
                    <th className="py-3 px-4">Processor</th>
                    <th className="py-3 px-4">Status</th>
                    <th className="py-3 px-4">Location</th>
                    <th className="py-3 px-4">Clips</th>
                    <th className="py-3 px-4">Storage</th>
                    <th className="py-3 px-4 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                  {loadingStorage && surveillanceCameras.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="py-8 text-center text-slate-400">
                        Loading surveillance cameras...
                      </td>
                    </tr>
                  ) : surveillanceCameras.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="py-10 text-center space-y-2">
                        <div className="text-slate-500 font-semibold">No surveillance cameras added yet.</div>
                        <button
                          type="button"
                          onClick={() => setCreateCamOpen(true)}
                          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white"
                        >
                          <Plus className="w-3.5 h-3.5" /> Add Your First Surveillance Camera
                        </button>
                      </td>
                    </tr>
                  ) : (
                    surveillanceCameras.map((cam) => (
                      <tr key={cam.device_id} className="hover:bg-slate-50/70 dark:hover:bg-slate-800/30">
                        <td className="py-3 px-4">
                          <div className="font-bold text-slate-900 dark:text-slate-100">{cam.device_name}</div>
                          <div className="font-mono text-[10px] text-slate-500">{cam.device_id}</div>
                          {cam.stream_source_masked && (
                            <div className="font-mono text-[10px] text-slate-400 truncate max-w-[220px]" title={cam.stream_source_masked}>
                              {cam.stream_source_masked}
                            </div>
                          )}
                        </td>
                        <td className="py-3 px-4">
                          {cam.parent_device_id ? (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300">
                              <Link2 className="w-3 h-3" /> {cam.parent_device_name || cam.parent_device_id}
                            </span>
                          ) : (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
                              <Cpu className="w-3 h-3" /> Standalone
                            </span>
                          )}
                        </td>
                        <td className="py-3 px-4">
                          <StatusBadge variant={cam.is_online ? 'success' : 'warning'} dot>
                            {cam.is_online ? 'Online' : 'Offline'}
                          </StatusBadge>
                        </td>
                        <td className="py-3 px-4 text-slate-600 dark:text-slate-300">
                          {cam.building_name || 'Campus'}
                          {cam.room_label ? ` · ${cam.room_label}` : ''}
                        </td>
                        <td className="py-3 px-4 font-mono font-bold">{cam.clip_count}</td>
                        <td className="py-3 px-4 font-mono">{formatBytes(cam.storage_bytes)}</td>
                        <td className="py-3 px-4 text-right">
                          <div className="inline-flex items-center gap-1.5">
                            {!cam.parent_device_id && (
                              <button
                                type="button"
                                onClick={() => handleIssueCamPairingCode(cam)}
                                title="Pair / Show QR Code"
                                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-bold bg-amber-500/15 text-amber-700 dark:text-amber-300 hover:bg-amber-500/25"
                              >
                                <QrCode className="w-3 h-3" /> Pair
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => {
                                setHistoryCameraId(cam.device_id);
                                setActiveTab('history');
                              }}
                              className="px-2.5 py-1 rounded-lg text-[11px] font-bold bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300"
                            >
                              History
                            </button>
                            <button
                              type="button"
                              onClick={() => navigate(`/dashboard/devices/${cam.device_id}`)}
                              className="px-2 py-1 rounded-lg text-[11px] font-semibold border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300"
                            >
                              Detail
                            </button>
                            <button
                              type="button"
                              onClick={() => setDeleteCamTarget(cam)}
                              title="Remove camera"
                              className="p-1.5 rounded-lg text-slate-400 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-500/10"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
  );
}
