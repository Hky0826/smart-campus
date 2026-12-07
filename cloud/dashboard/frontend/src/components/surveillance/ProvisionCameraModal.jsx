import {
  Camera,
  Cpu,
  Link2,
  Server,
  X,
} from 'lucide-react';

export function ProvisionCameraModal({
  campusNodes,
  handleCreateSurveillanceCamera,
  newCamIp,
  newCamMode,
  newCamName,
  newCamNodeId,
  newCamParentHubId,
  newCamStreamSource,
  savingCam,
  setCreateCamOpen,
  setNewCamIp,
  setNewCamMode,
  setNewCamName,
  setNewCamNodeId,
  setNewCamParentHubId,
  setNewCamStreamSource,
  surveillanceHubs = [],
}) {
  const isHub = newCamMode === 'HUB';
  const isHubCamera = newCamMode === 'HUB_CAMERA';

  return (
    <div
      className="fixed inset-0 z-[90] flex items-center justify-center bg-slate-900/50 p-4"
      onClick={() => setCreateCamOpen(false)}
    >
      <div
        className="w-full max-w-lg rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between mb-4">
          <div className="flex items-center gap-2">
            {isHub ? (
              <Server className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
            ) : (
              <Camera className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
            )}
            <h3 className="text-base font-bold text-slate-900 dark:text-slate-100">
              {isHub
                ? 'Add Processing Hub (Multi-Camera)'
                : isHubCamera
                  ? 'Attach Camera to Processing Hub'
                  : 'Add Standalone Surveillance Camera'}
            </h3>
          </div>
          <button type="button" onClick={() => setCreateCamOpen(false)} className="p-1 text-slate-400">
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* 3-Way Mode Selector */}
        <div className="grid grid-cols-3 gap-2 mb-4">
          <button
            type="button"
            onClick={() => setNewCamMode('HUB_CAMERA')}
            className={`p-2.5 rounded-xl border text-left transition ${
              isHubCamera
                ? 'border-indigo-500 bg-indigo-50/70 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300'
                : 'border-slate-200 dark:border-slate-800 text-slate-600 dark:text-slate-400 hover:border-slate-300'
            }`}
          >
            <div className="flex items-center gap-1.5 text-xs font-bold">
              <Link2 className="w-3.5 h-3.5" /> Hub Camera
            </div>
            <div className="text-[10px] opacity-80 mt-0.5">RTSP/IP cam on a hub</div>
          </button>
          <button
            type="button"
            onClick={() => setNewCamMode('HUB')}
            className={`p-2.5 rounded-xl border text-left transition ${
              isHub
                ? 'border-indigo-500 bg-indigo-50/70 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300'
                : 'border-slate-200 dark:border-slate-800 text-slate-600 dark:text-slate-400 hover:border-slate-300'
            }`}
          >
            <div className="flex items-center gap-1.5 text-xs font-bold">
              <Server className="w-3.5 h-3.5" /> Processing Hub
            </div>
            <div className="text-[10px] opacity-80 mt-0.5">1 processor → N cams</div>
          </button>
          <button
            type="button"
            onClick={() => setNewCamMode('STANDALONE')}
            className={`p-2.5 rounded-xl border text-left transition ${
              !isHub && !isHubCamera
                ? 'border-indigo-500 bg-indigo-50/70 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300'
                : 'border-slate-200 dark:border-slate-800 text-slate-600 dark:text-slate-400 hover:border-slate-300'
            }`}
          >
            <div className="flex items-center gap-1.5 text-xs font-bold">
              <Cpu className="w-3.5 h-3.5" /> Standalone
            </div>
            <div className="text-[10px] opacity-80 mt-0.5">1 processor = 1 cam</div>
          </button>
        </div>

        <form onSubmit={handleCreateSurveillanceCamera} className="space-y-4">
          {isHubCamera && (
            <div>
              <label className="block text-xs font-bold uppercase text-slate-500 mb-1">
                Processing Hub *
              </label>
              <select
                required
                value={newCamParentHubId}
                onChange={(e) => setNewCamParentHubId(e.target.value)}
                className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm"
              >
                <option value="">Select a processing hub...</option>
                {surveillanceHubs.map((hub) => (
                  <option key={hub.device_id} value={hub.device_id}>
                    {hub.device_name} ({hub.device_id}) — {hub.managed_camera_count} cam{hub.managed_camera_count === 1 ? '' : 's'}
                  </option>
                ))}
              </select>
              {surveillanceHubs.length === 0 && (
                <p className="text-[11px] text-amber-600 dark:text-amber-400 mt-1">
                  No processing hubs registered yet. Switch to &ldquo;Processing Hub&rdquo; first to create one.
                </p>
              )}
            </div>
          )}

          <div>
            <label className="block text-xs font-bold uppercase text-slate-500 mb-1">
              {isHub ? 'Hub Name *' : 'Camera Name *'}
            </label>
            <input
              type="text"
              required
              value={newCamName}
              onChange={(e) => setNewCamName(e.target.value)}
              placeholder={
                isHub
                  ? 'e.g. Block A Server Room Hub 1'
                  : 'e.g. Main Lobby Ceiling Cam 1'
              }
              className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm"
            />
          </div>

          <div>
            <label className="block text-xs font-bold uppercase text-slate-500 mb-1">
              {isHub ? 'Hub Physical Location Node *' : 'Camera Campus Location Node *'}
            </label>
            <select
              required
              value={newCamNodeId}
              onChange={(e) => setNewCamNodeId(e.target.value)}
              className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm"
            >
              <option value="">Select location...</option>
              {campusNodes.map((n) => (
                <option key={n.node_id} value={n.node_id}>
                  {n.room_label || `Node #${n.node_id}`} ({n.node_type})
                </option>
              ))}
            </select>
          </div>

          {isHubCamera ? (
            <div>
              <label className="block text-xs font-bold uppercase text-slate-500 mb-1">
                Camera Stream Source (RTSP / HTTP / Device) *
              </label>
              <input
                type="text"
                required
                value={newCamStreamSource}
                onChange={(e) => setNewCamStreamSource(e.target.value)}
                placeholder="rtsp://user:pass@192.168.1.50:554/stream1"
                className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm font-mono"
              />
              <p className="text-[11px] text-slate-500 mt-1">
                Stored encrypted at rest and pushed securely to the selected hub. Credentials are never shown in plain text.
              </p>
            </div>
          ) : (
            <div>
              <label className="block text-xs font-bold uppercase text-slate-500 mb-1">
                IP Address (Optional)
              </label>
              <input
                type="text"
                value={newCamIp}
                onChange={(e) => setNewCamIp(e.target.value)}
                placeholder="192.168.1.60"
                className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm"
              />
            </div>
          )}

          <p className="text-[11px] text-slate-500">
            {isHub
              ? 'Creates a SURVEILLANCE_HUB processor with a one-time pairing code. Attach multiple sealed IP/RTSP cameras to it without pairing each camera.'
              : isHubCamera
                ? 'Attaches a SURVEILLANCE_CAM to the selected hub. No separate QR pairing is needed — the hub hot-reloads the stream automatically.'
                : 'Creates a standalone SURVEILLANCE_CAM (1 processor = 1 camera) with continuous 60-second recording and QR pairing.'}
          </p>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => setCreateCamOpen(false)}
              className="px-4 py-2 rounded-xl text-sm font-semibold bg-slate-100 dark:bg-slate-800"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={savingCam || (isHubCamera && surveillanceHubs.length === 0)}
              className="px-4 py-2 rounded-xl text-sm font-bold bg-indigo-600 hover:bg-indigo-700 text-white disabled:opacity-40"
            >
              {savingCam
                ? 'Provisioning...'
                : isHub
                  ? 'Add & Pair Hub'
                  : isHubCamera
                    ? 'Attach Camera to Hub'
                    : 'Add & Pair Camera'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
