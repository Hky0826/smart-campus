import { AlertTriangle, Camera, CircleDot, Cpu, History, Maximize2, Users, Video, VideoOff } from 'lucide-react';

export function LiveCameraTile({
  camera,
  livePacket,
  selected = false,
  showOverlays = true,
  onSelect,
  onManualRecord,
  onOpenHistory,
  recordingBusy = false,
}) {
  const isSurveillance = camera.camera_category === 'SURVEILLANCE';
  const frameB64 = livePacket?.jpeg_b64 || null;
  const onScreen = livePacket?.on_screen || camera.live?.on_screen || [];
  const personCount = livePacket?.person_count ?? camera.live?.person_count ?? 0;
  const fps = livePacket?.fps ?? camera.live?.fps;
  const hasWatchlist = onScreen.some((p) => p.is_watchlist);

  // Parse resolution for normalized SVG overlay boxes if available
  let frameW = 640;
  let frameH = 480;
  const resStr = livePacket?.resolution || camera.live?.resolution || '';
  if (resStr.includes('x')) {
    const [w, h] = resStr.split('x').map(Number);
    if (w > 0 && h > 0) {
      frameW = w;
      frameH = h;
    }
  }

  return (
    <div
      onClick={() => onSelect && onSelect(camera)}
      className={`group rounded-2xl border overflow-hidden bg-slate-950 transition-all cursor-pointer flex flex-col ${
        hasWatchlist
          ? 'border-red-500 ring-2 ring-red-500/30'
          : selected
            ? 'border-indigo-500 ring-2 ring-indigo-500/25'
            : 'border-slate-200 dark:border-slate-800 hover:border-indigo-400'
      }`}
    >
      {/* Video Viewport */}
      <div className="relative aspect-video bg-slate-900 flex items-center justify-center overflow-hidden">
        {frameB64 ? (
          <img
            src={`data:image/jpeg;base64,${frameB64}`}
            alt={camera.device_name}
            className="w-full h-full object-cover select-none"
          />
        ) : (
          <div className="flex flex-col items-center justify-center text-slate-400 px-4 text-center gap-2">
            {camera.is_online ? (
              <>
                <Video className="w-8 h-8 text-indigo-400/80 animate-pulse" />
                <div className="text-xs font-semibold text-slate-300">
                  {camera.ws_connected ? 'Waiting for live frames...' : 'Online (idle — no WS stream)'}
                </div>
                <div className="text-[11px] text-slate-500">
                  Continuous footage is indexed in Camera History &amp; Person Search
                </div>
              </>
            ) : (
              <>
                <VideoOff className="w-8 h-8 text-slate-600" />
                <div className="text-xs font-semibold text-slate-400">Camera Offline</div>
              </>
            )}
          </div>
        )}

        {/* AI Bounding-Box Overlay */}
        {showOverlays && frameB64 && onScreen.length > 0 && (
          <svg
            viewBox={`0 0 ${frameW} ${frameH}`}
            preserveAspectRatio="xMidYMid slice"
            className="absolute inset-0 w-full h-full pointer-events-none"
          >
            {onScreen.map((p, idx) => {
              if (!Array.isArray(p.bbox) || p.bbox.length < 4) return null;
              const [x1, y1, x2, y2] = p.bbox;
              const w = Math.max(2, x2 - x1);
              const h = Math.max(2, y2 - y1);
              const stroke = p.is_watchlist
                ? '#ef4444'
                : p.recognition_status === 'RECOGNIZED'
                  ? '#10b981'
                  : '#f59e0b';
              return (
                <g key={`${p.track_id ?? idx}`}>
                  <rect
                    x={x1}
                    y={y1}
                    width={w}
                    height={h}
                    fill="none"
                    stroke={stroke}
                    strokeWidth="3"
                    rx="4"
                  />
                  <rect
                    x={x1}
                    y={Math.max(0, y1 - 24)}
                    width={Math.min(frameW - x1, Math.max(110, (p.full_name?.length || 8) * 9))}
                    height="22"
                    fill={stroke}
                    rx="4"
                  />
                  <text
                    x={x1 + 6}
                    y={Math.max(15, y1 - 8)}
                    fill="#ffffff"
                    fontSize="13"
                    fontWeight="700"
                    fontFamily="system-ui, sans-serif"
                  >
                    {p.full_name}
                    {p.confidence ? ` ${Math.round(p.confidence * 100)}%` : ''}
                  </text>
                </g>
              );
            })}
          </svg>
        )}

        {/* Top-Left Source & Status HUD */}
        <div className="absolute top-2.5 left-2.5 flex flex-wrap items-center gap-1.5">
          <span
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-bold uppercase tracking-wider backdrop-blur-xs ${
              isSurveillance
                ? 'bg-indigo-600/90 text-white'
                : 'bg-emerald-600/90 text-white'
            }`}
          >
            {isSurveillance ? <Camera className="w-3 h-3" /> : <Cpu className="w-3 h-3" />}
            {isSurveillance ? 'Surveillance' : 'Access Gate'}
          </span>

          <span
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-bold backdrop-blur-xs ${
              frameB64
                ? 'bg-red-600/90 text-white'
                : camera.is_online
                  ? 'bg-slate-900/80 text-emerald-300'
                  : 'bg-slate-900/80 text-slate-400'
            }`}
          >
            <span
              className={`w-1.5 h-1.5 rounded-full ${
                frameB64 ? 'bg-white animate-pulse' : camera.is_online ? 'bg-emerald-400' : 'bg-slate-500'
              }`}
            />
            {frameB64 ? `LIVE${fps ? ` · ${fps} FPS` : ''}` : camera.is_online ? 'ONLINE' : 'OFFLINE'}
          </span>
        </div>

        {/* Top-Right Person Count / Watchlist Badge */}
        <div className="absolute top-2.5 right-2.5 flex items-center gap-1.5">
          {hasWatchlist && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-extrabold bg-red-600 text-white animate-pulse">
              <AlertTriangle className="w-3 h-3" /> WATCHLIST
            </span>
          )}
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-bold bg-slate-900/80 text-white backdrop-blur-xs">
            <Users className="w-3 h-3 text-indigo-300" /> {personCount}
          </span>
        </div>

        {/* Bottom On-Screen Name Chips */}
        {onScreen.length > 0 && (
          <div className="absolute bottom-2 left-2 right-2 flex flex-wrap gap-1 pointer-events-none">
            {onScreen.slice(0, 4).map((p, idx) => (
              <span
                key={`${p.track_id ?? idx}`}
                className={`px-2 py-0.5 rounded-md text-[10px] font-bold backdrop-blur-xs ${
                  p.is_watchlist
                    ? 'bg-red-600/90 text-white'
                    : p.recognition_status === 'RECOGNIZED'
                      ? 'bg-emerald-600/90 text-white'
                      : 'bg-amber-500/90 text-slate-950'
                }`}
              >
                {p.full_name}
              </span>
            ))}
            {onScreen.length > 4 && (
              <span className="px-2 py-0.5 rounded-md text-[10px] font-bold bg-slate-900/85 text-white">
                +{onScreen.length - 4} more
              </span>
            )}
          </div>
        )}
      </div>

      {/* Footer Controls */}
      <div className="px-3.5 py-2.5 bg-white dark:bg-slate-900 flex items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="text-xs font-extrabold text-slate-900 dark:text-slate-100 truncate">
            {camera.device_name}
          </div>
          <div className="text-[11px] text-slate-500 truncate">
            {camera.building_name || 'Campus'}
            {camera.floor_level ? ` · L${camera.floor_level}` : ''}
            {camera.room_label ? ` · ${camera.room_label}` : ''}
          </div>
        </div>
        <div className="flex items-center gap-1 shrink-0" onClick={(e) => e.stopPropagation()}>
          <button
            type="button"
            disabled={!camera.ws_connected || recordingBusy}
            onClick={() => onManualRecord && onManualRecord(camera)}
            title="Record 30s evidence clip now"
            className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:border-red-400 hover:text-red-600 disabled:opacity-40 transition-colors"
          >
            <CircleDot className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => onOpenHistory && onOpenHistory(camera)}
            title="View camera history & clips"
            className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:border-indigo-400 hover:text-indigo-600 transition-colors"
          >
            <History className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => onSelect && onSelect(camera, true)}
            title="Focus camera"
            className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:border-indigo-400 hover:text-indigo-600 transition-colors"
          >
            <Maximize2 className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
    </div>
  );
}
