import {
  Camera,
  X,
} from 'lucide-react';

export function ProvisionCameraModal({
  campusNodes,
  handleCreateSurveillanceCamera,
  newCamIp,
  newCamName,
  newCamNodeId,
  savingCam,
  setCreateCamOpen,
  setNewCamIp,
  setNewCamName,
  setNewCamNodeId,
}) {
  return (
        <div
          className="fixed inset-0 z-[90] flex items-center justify-center bg-slate-900/50 p-4"
          onClick={() => setCreateCamOpen(false)}
        >
          <div
            className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between mb-4">
              <div className="flex items-center gap-2">
                <Camera className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
                <h3 className="text-base font-bold text-slate-900 dark:text-slate-100">
                  Add Surveillance Camera
                </h3>
              </div>
              <button type="button" onClick={() => setCreateCamOpen(false)} className="p-1 text-slate-400">
                <X className="w-4 h-4" />
              </button>
            </div>
            <form onSubmit={handleCreateSurveillanceCamera} className="space-y-4">
              <div>
                <label className="block text-xs font-bold uppercase text-slate-500 mb-1">Camera Name *</label>
                <input
                  type="text"
                  required
                  value={newCamName}
                  onChange={(e) => setNewCamName(e.target.value)}
                  placeholder="e.g. Main Lobby Ceiling Cam 1"
                  className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm"
                />
              </div>
              <div>
                <label className="block text-xs font-bold uppercase text-slate-500 mb-1">Campus Location Node *</label>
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
              <div>
                <label className="block text-xs font-bold uppercase text-slate-500 mb-1">IP Address (Optional)</label>
                <input
                  type="text"
                  value={newCamIp}
                  onChange={(e) => setNewCamIp(e.target.value)}
                  placeholder="192.168.1.60"
                  className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm"
                />
              </div>
              <p className="text-[11px] text-slate-500">
                Device type is automatically set to <code>SURVEILLANCE_CAM</code> with continuous 60-second footage recording and QR pairing.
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
                  disabled={savingCam}
                  className="px-4 py-2 rounded-xl text-sm font-bold bg-indigo-600 hover:bg-indigo-700 text-white"
                >
                  {savingCam ? 'Provisioning...' : 'Add & Pair Camera'}
                </button>
              </div>
            </form>
          </div>
        </div>
  );
}
