import {
  Eye,
  EyeOff,
  Users,
} from 'lucide-react';
import { StatusBadge } from '../ui/StatusBadge';
import { LiveCameraTile } from './LiveCameraTile';

export function LiveWallSection({
  accessControlCameras,
  allCameras,
  focusedCameraId,
  gridClass,
  gridCols,
  handleManualRecord,
  jumpToUserFootage,
  liveCategory,
  livePackets,
  liveRoster,
  loadingCameras,
  navigate,
  recordingCameraId,
  setActiveTab,
  setFocusedCameraId,
  setGridCols,
  setHistoryCameraId,
  setLiveCategory,
  setShowOverlays,
  showOverlays,
  surveillanceCameras,
  wsConnected,
}) {
  return (
        <div className="space-y-4">
          {/* Live Controls Toolbar */}
          <div className="flex flex-wrap items-center justify-between gap-3 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-3">
            <div className="flex flex-wrap items-center gap-1.5">
              {[
                { id: 'ALL', label: `All Cameras (${allCameras.length})` },
                { id: 'SURVEILLANCE', label: `Surveillance Only (${surveillanceCameras.length})` },
                { id: 'ACCESS_CONTROL', label: `Access Gates Only (${accessControlCameras.length})` },
              ].map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => {
                    setLiveCategory(opt.id);
                    setFocusedCameraId(null);
                  }}
                  className={`px-3 py-1.5 rounded-xl text-xs font-bold transition-colors ${
                    liveCategory === opt.id
                      ? 'bg-indigo-600 text-white'
                      : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <span
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] font-bold ${
                  wsConnected
                    ? 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                    : 'bg-slate-100 dark:bg-slate-800 text-slate-500'
                }`}
              >
                <span className={`w-1.5 h-1.5 rounded-full ${wsConnected ? 'bg-emerald-500 animate-pulse' : 'bg-slate-400'}`} />
                {wsConnected ? 'Live Relay Connected' : 'Relay Idle'}
              </span>

              <button
                type="button"
                onClick={() => setShowOverlays((v) => !v)}
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-xl text-xs font-bold border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 hover:border-indigo-400"
              >
                {showOverlays ? <Eye className="w-3.5 h-3.5 text-indigo-500" /> : <EyeOff className="w-3.5 h-3.5" />}
                AI Overlays
              </button>

              <div className="inline-flex rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 p-0.5">
                {[1, 2, 3].map((n) => (
                  <button
                    key={n}
                    type="button"
                    onClick={() => setGridCols(n)}
                    className={`px-2.5 py-1 rounded-lg text-[11px] font-bold ${
                      gridCols === n
                        ? 'bg-white dark:bg-slate-800 text-indigo-600 dark:text-indigo-400 shadow-xs'
                        : 'text-slate-500'
                    }`}
                  >
                    {n}×{n}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 xl:grid-cols-4 gap-5">
            {/* Camera Feeds Area (Separated into Surveillance vs Access Control) */}
            <div className="xl:col-span-3 space-y-6">
              {loadingCameras ? (
                <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-16 text-center text-sm text-slate-500">
                  Loading camera fleet...
                </div>
              ) : allCameras.length === 0 ? (
                <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-12 text-center space-y-2">
                  <p className="text-sm font-bold text-slate-700 dark:text-slate-200">No cameras provisioned yet</p>
                  <p className="text-xs text-slate-500">Pair a Surveillance Camera or Edge Gate from Edge Devices to view live streams here.</p>
                </div>
              ) : (
                <>
                  {/* Section A: Dedicated Surveillance Cameras */}
                  {(liveCategory === 'ALL' || liveCategory === 'SURVEILLANCE') && (
                    <div className="space-y-3">
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2">
                          <span className="w-2.5 h-2.5 rounded-full bg-indigo-600" />
                          <h2 className="text-sm font-extrabold uppercase tracking-wider text-slate-700 dark:text-slate-200">
                            Surveillance Cameras ({surveillanceCameras.length})
                          </h2>
                        </div>
                        <span className="text-[11px] text-slate-400">Continuous 60s rolling footage</span>
                      </div>

                      {surveillanceCameras.length === 0 ? (
                        <div className="rounded-2xl border border-dashed border-slate-200 dark:border-slate-800 p-6 text-center text-xs text-slate-400">
                          No dedicated <code>SURVEILLANCE_CAM</code> devices registered yet.
                        </div>
                      ) : (
                        <div className={`grid ${gridClass} gap-4`}>
                          {surveillanceCameras.map((cam) => (
                            <LiveCameraTile
                              key={cam.device_id}
                              camera={cam}
                              livePacket={livePackets[cam.device_id]}
                              selected={focusedCameraId === cam.device_id}
                              showOverlays={showOverlays}
                              recordingBusy={recordingCameraId === cam.device_id}
                              onSelect={(c, focusGrid) => {
                                setFocusedCameraId((prev) => (prev === c.device_id && !focusGrid ? null : c.device_id));
                                if (focusGrid) setGridCols(1);
                              }}
                              onManualRecord={handleManualRecord}
                              onOpenHistory={(c) => {
                                setHistoryCameraId(c.device_id);
                                setActiveTab('history');
                              }}
                            />
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  {/* Section B: Access Control Gates & Kiosks */}
                  {(liveCategory === 'ALL' || liveCategory === 'ACCESS_CONTROL') && (
                    <div className="space-y-3">
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2">
                          <span className="w-2.5 h-2.5 rounded-full bg-emerald-600" />
                          <h2 className="text-sm font-extrabold uppercase tracking-wider text-slate-700 dark:text-slate-200">
                            Access Control Gates &amp; Kiosks ({accessControlCameras.length})
                          </h2>
                        </div>
                        <span className="text-[11px] text-slate-400">Entry gate &amp; kiosk cameras</span>
                      </div>

                      {accessControlCameras.length === 0 ? (
                        <div className="rounded-2xl border border-dashed border-slate-200 dark:border-slate-800 p-6 text-center text-xs text-slate-400">
                          No Access Control gate/kiosk devices registered.
                        </div>
                      ) : (
                        <div className={`grid ${gridClass} gap-4`}>
                          {accessControlCameras.map((cam) => (
                            <LiveCameraTile
                              key={cam.device_id}
                              camera={cam}
                              livePacket={livePackets[cam.device_id]}
                              selected={focusedCameraId === cam.device_id}
                              showOverlays={showOverlays}
                              recordingBusy={recordingCameraId === cam.device_id}
                              onSelect={(c, focusGrid) => {
                                setFocusedCameraId((prev) => (prev === c.device_id && !focusGrid ? null : c.device_id));
                                if (focusGrid) setGridCols(1);
                              }}
                              onManualRecord={handleManualRecord}
                              onOpenHistory={(c) => {
                                setHistoryCameraId(c.device_id);
                                setActiveTab('history');
                              }}
                            />
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </>
              )}
            </div>

            {/* Right Panel: "On Screen Now" Live Identity Roster */}
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 flex flex-col gap-3 self-start">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-1.5">
                  <Users className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
                  <h3 className="text-sm font-extrabold text-slate-900 dark:text-slate-100">On Screen Now</h3>
                </div>
                {focusedCameraId && (
                  <button
                    type="button"
                    onClick={() => setFocusedCameraId(null)}
                    className="text-[11px] font-bold text-indigo-600 hover:underline"
                  >
                    All Cams
                  </button>
                )}
              </div>
              <p className="text-[11px] text-slate-500">
                {focusedCameraId
                  ? `Showing live detections on ${allCameras.find((c) => c.device_id === focusedCameraId)?.device_name || focusedCameraId}.`
                  : 'Real-time people currently detected across all active camera feeds.'}
              </p>

              {liveRoster.length === 0 ? (
                <div className="py-10 text-center text-xs text-slate-400 border border-dashed border-slate-200 dark:border-slate-800 rounded-xl">
                  No people currently detected on live feeds.
                </div>
              ) : (
                <div className="space-y-2 max-h-[520px] overflow-y-auto scrollbar-thin">
                  {liveRoster.map((p, idx) => (
                    <div
                      key={`${p.device_id}-${p.track_id ?? idx}`}
                      className={`p-3 rounded-xl border space-y-2 ${
                        p.is_watchlist
                          ? 'border-red-300 dark:border-red-500/40 bg-red-50/70 dark:bg-red-500/10'
                          : 'border-slate-200 dark:border-slate-800 bg-slate-50/60 dark:bg-slate-950/60'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="text-xs font-extrabold text-slate-900 dark:text-slate-100 truncate">
                            {p.full_name}
                          </div>
                          <div className="text-[10px] text-slate-500 truncate">
                            {p.device_name} · {p.camera_category === 'SURVEILLANCE' ? 'Surveillance' : 'Access Gate'}
                          </div>
                        </div>
                        <StatusBadge
                          variant={
                            p.is_watchlist
                              ? 'danger'
                              : p.recognition_status === 'RECOGNIZED'
                                ? 'success'
                                : 'warning'
                          }
                        >
                          {p.is_watchlist ? 'Watchlist' : p.confidence ? `${Math.round(p.confidence * 100)}%` : p.recognition_status}
                        </StatusBadge>
                      </div>

                      {p.user_id && (
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => jumpToUserFootage(p.user_id, p.full_name)}
                            className="flex-1 py-1 rounded-lg text-[11px] font-bold bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-500/25"
                          >
                            Find Footage
                          </button>
                          <button
                            type="button"
                            onClick={() => navigate(`/dashboard/users/${p.user_id}`)}
                            className="px-2.5 py-1 rounded-lg text-[11px] font-semibold border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:border-indigo-400"
                          >
                            Profile
                          </button>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
  );
}
