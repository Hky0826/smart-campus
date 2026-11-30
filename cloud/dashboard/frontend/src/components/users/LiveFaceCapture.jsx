import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  Camera,
  CheckCircle2,
  CircleDot,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  VideoOff,
} from 'lucide-react';
import { cloudApi } from '../../lib/cloudApi';

export const LIVE_POSES = [
  {
    id: 'front',
    short: 'Front',
    title: 'Look Straight',
    instruction: 'Look straight ahead',
    icon: CircleDot,
    targetX: 0,
    targetY: 0,
  },
  {
    id: 'left_30',
    short: 'Left',
    title: 'Turn Left',
    instruction: 'Turn slightly left',
    icon: ArrowLeft,
    targetX: -0.75,
    targetY: 0,
  },
  {
    id: 'right_30',
    short: 'Right',
    title: 'Turn Right',
    instruction: 'Turn slightly right',
    icon: ArrowRight,
    targetX: 0.75,
    targetY: 0,
  },
  {
    id: 'slightly_up',
    short: 'Up',
    title: 'Look Up',
    instruction: 'Tilt slightly up',
    icon: ArrowUp,
    targetX: 0,
    targetY: -0.7,
  },
  {
    id: 'slightly_down',
    short: 'Down',
    title: 'Look Down',
    instruction: 'Tilt slightly down',
    icon: ArrowDown,
    targetX: 0,
    targetY: 0.7,
  },
];

export function LiveFaceCapture({ endpoints, onSuccess, onCancel, compact = false }) {
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const streamRef = useRef(null);
  const scanningRef = useRef(false);
  const pollTimerRef = useRef(null);
  const inFlightRef = useRef(false);
  const activePoseIdxRef = useRef(0);
  const retakingSingleRef = useRef(false);

  // phase: 'init' | 'ready' | 'scanning' | 'review' | 'saving' | 'done' | 'error'
  const [phase, setPhase] = useState('init');
  const [cameraError, setCameraError] = useState('');
  const [activePoseIdx, setActivePoseIdx] = useState(0);
  const [capturedThumbs, setCapturedThumbs] = useState({});
  const [guidance, setGuidance] = useState('Position your face inside the oval to begin.');
  const [faceDetected, setFaceDetected] = useState(false);
  const [holding, setHolding] = useState(false);
  const [poseProgress, setPoseProgress] = useState(0);
  const [headPos, setHeadPos] = useState({ dx: 0, dy: 0 });
  const [flashPose, setFlashPose] = useState('');
  const [saveProgress, setSaveProgress] = useState(0);
  const [saveError, setSaveError] = useState('');
  const [manualBusy, setManualBusy] = useState(false);

  const stopPolling = useCallback(() => {
    scanningRef.current = false;
    if (pollTimerRef.current) {
      clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  const stopCamera = useCallback(() => {
    stopPolling();
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
  }, [stopPolling]);

  const startCamera = useCallback(async () => {
    stopCamera();
    setCameraError('');
    setSaveError('');
    setPhase('init');

    try {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        throw new Error(
          'Camera access is unavailable in this browser context. Please use HTTPS or http://localhost and allow camera permissions.'
        );
      }
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          video: {
            facingMode: { ideal: 'user' },
            width: { ideal: 4096 },
            height: { ideal: 2160 },
          },
          audio: false,
        });
      } catch {
        stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user' }, audio: false }).catch(() =>
          navigator.mediaDevices.getUserMedia({ video: true, audio: false })
        );
      }
      // Request the sensor's highest supported resolution if exposed by capabilities
      const videoTrack = stream.getVideoTracks?.()[0];
      if (videoTrack?.getCapabilities && videoTrack?.applyConstraints) {
        try {
          const caps = videoTrack.getCapabilities();
          const maxW = caps?.width?.max;
          const maxH = caps?.height?.max;
          if (maxW && maxH) {
            await videoTrack.applyConstraints({
              width: { ideal: maxW },
              height: { ideal: maxH },
            });
          }
        } catch {
          // Keep the stream's negotiated resolution if applyConstraints is unsupported
        }
      }
      streamRef.current = stream;
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
        await videoRef.current.play().catch(() => {});
      }
      setPhase('ready');
      setGuidance('Face the camera in good lighting, then click Start Guided Capture.');
    } catch (err) {
      let msg = err?.message || 'Camera permission denied.';
      if (err?.name === 'NotAllowedError') {
        msg =
          'Camera permission was denied. Allow camera access in your browser address bar and ensure no other app (Zoom, Teams, OBS) is locking the webcam.';
      } else if (err?.name === 'NotFoundError') {
        msg = 'No camera was found on this device.';
      }
      setCameraError(msg);
      setPhase('error');
    }
  }, [stopCamera]);

  useEffect(() => {
    startCamera();
    return () => {
      stopCamera();
    };
  }, [startCamera, stopCamera]);

  const captureCanvasBlob = useCallback(() => {
    return new Promise((resolve) => {
      const video = videoRef.current;
      const canvas = canvasRef.current;
      if (!video || !canvas || video.readyState < 2) {
        resolve({ blob: null, dataUrl: '' });
        return;
      }
      const vw = video.videoWidth || 1920;
      const vh = video.videoHeight || 1080;
      // Keep live preview at max sensor resolution; cap upload at <= 960px for sharp crops + fast transfer
      const maxDim = 960;
      const scale = Math.min(1, maxDim / Math.max(vw, vh));
      const w = Math.round(vw * scale);
      const h = Math.round(vh * scale);
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext('2d');
      // Raw unmirrored frame for backend landmark geometry consistency
      ctx.drawImage(video, 0, 0, w, h);

      // Crisp mirrored thumbnail preserving camera aspect ratio
      const thumbW = 280;
      const thumbH = Math.max(120, Math.round((h / w) * thumbW));
      const thumbCanvas = document.createElement('canvas');
      thumbCanvas.width = thumbW;
      thumbCanvas.height = thumbH;
      const tCtx = thumbCanvas.getContext('2d');
      tCtx.translate(thumbW, 0);
      tCtx.scale(-1, 1);
      tCtx.drawImage(video, 0, 0, thumbW, thumbH);
      const dataUrl = thumbCanvas.toDataURL('image/jpeg', 0.85);

      canvas.toBlob(
        (blob) => resolve({ blob, dataUrl }),
        'image/jpeg',
        0.90
      );
    });
  }, []);

  const sendFrameForPose = useCallback(
    async (poseIndex, forceCapture = false) => {
      const poseDef = LIVE_POSES[poseIndex];
      if (!poseDef) return null;
      const { blob, dataUrl } = await captureCanvasBlob();
      if (!blob) return null;

      const fd = new FormData();
      fd.append('file', new File([blob], `${poseDef.id}.jpg`, { type: 'image/jpeg' }));

      const sep = endpoints.frame.includes('?') ? '&' : '?';
      const url = `${endpoints.frame}${sep}target_pose=${encodeURIComponent(poseDef.id)}${
        forceCapture ? '&force_capture=true' : ''
      }`;
      const res = await cloudApi.post(url, fd);
      return { res, dataUrl, poseDef };
    },
    [captureCanvasBlob, endpoints.frame]
  );

  const scheduleNextPoll = useCallback(
    (delayMs = 320) => {
      if (!scanningRef.current) return;
      pollTimerRef.current = setTimeout(async () => {
        if (!scanningRef.current || inFlightRef.current) {
          if (scanningRef.current) scheduleNextPoll(200);
          return;
        }
        inFlightRef.current = true;
        try {
          const idx = activePoseIdxRef.current;
          const out = await sendFrameForPose(idx, false);
          if (!scanningRef.current) return;

          if (out?.res) {
            const { res, dataUrl, poseDef } = out;
            setFaceDetected(Boolean(res.face_detected));
            setHolding(Boolean(res.holding));
            setPoseProgress(Number(res.pose_progress || 0));
            setHeadPos({
              dx: Number(res.head_dx || 0),
              dy: Number(res.head_dy || 0),
            });
            if (res.guidance) setGuidance(res.guidance);

            if (res.success) {
              setHolding(false);
              setCapturedThumbs((prev) => ({ ...prev, [poseDef.id]: dataUrl }));
              setFlashPose(poseDef.id);
              setTimeout(() => setFlashPose(''), 550);

              if (retakingSingleRef.current) {
                retakingSingleRef.current = false;
                stopPolling();
                setPhase('review');
                setGuidance('Pose updated.');
                return;
              }

              const nextIdx = idx + 1;
              if (nextIdx < LIVE_POSES.length) {
                activePoseIdxRef.current = nextIdx;
                setActivePoseIdx(nextIdx);
                setPoseProgress(0);
                setGuidance(LIVE_POSES[nextIdx].instruction);
                scheduleNextPoll(950);
                return;
              } else {
                stopPolling();
                setPhase('review');
                setGuidance('All 5 poses captured.');
                return;
              }
            }
          }
        } catch (err) {
          if (scanningRef.current) {
            setGuidance(err?.message || 'Adjust your position and hold still.');
          }
        } finally {
          inFlightRef.current = false;
        }
        if (scanningRef.current) scheduleNextPoll(320);
      }, delayMs);
    },
    [sendFrameForPose, stopPolling]
  );

  const startGuidedSession = async () => {
    setSaveError('');
    setCapturedThumbs({});
    setPoseProgress(0);
    setHeadPos({ dx: 0, dy: 0 });
    retakingSingleRef.current = false;

    try {
      await cloudApi.post(endpoints.start, {});
      activePoseIdxRef.current = 0;
      setActivePoseIdx(0);
      setPhase('scanning');
      setGuidance(LIVE_POSES[0].instruction);
      scanningRef.current = true;
      scheduleNextPoll(250);
    } catch (err) {
      setSaveError(err?.message || 'Could not start live enrollment session.');
    }
  };

  const handleManualCapture = async () => {
    if (manualBusy) return;
    setManualBusy(true);
    setSaveError('');
    const wasScanning = scanningRef.current;
    stopPolling();
    try {
      const idx = activePoseIdxRef.current;
      const out = await sendFrameForPose(idx, true);
      if (out?.res?.success) {
        const { dataUrl, poseDef } = out;
        setCapturedThumbs((prev) => ({ ...prev, [poseDef.id]: dataUrl }));
        setFlashPose(poseDef.id);
        setTimeout(() => setFlashPose(''), 550);

        if (retakingSingleRef.current) {
          retakingSingleRef.current = false;
          setPhase('review');
          setGuidance('Pose updated! Review your photos and click Save Face ID.');
          return;
        }

        const nextIdx = idx + 1;
        if (nextIdx < LIVE_POSES.length) {
          activePoseIdxRef.current = nextIdx;
          setActivePoseIdx(nextIdx);
          setPoseProgress(0);
          setGuidance(LIVE_POSES[nextIdx].instruction);
          if (wasScanning) {
            scanningRef.current = true;
            scheduleNextPoll(550);
          }
        } else {
          setPhase('review');
          setGuidance('All 5 angles captured! Review them below or retake any angle.');
        }
      } else {
        setGuidance(out?.res?.guidance || 'No clear face detected. Center your face and try again.');
        if (wasScanning) {
          scanningRef.current = true;
          scheduleNextPoll(320);
        }
      }
    } catch (err) {
      setSaveError(err?.message || 'Manual capture failed.');
      if (wasScanning) {
        scanningRef.current = true;
        scheduleNextPoll(320);
      }
    } finally {
      setManualBusy(false);
    }
  };

  const handleRetakePose = (idx) => {
    setSaveError('');
    retakingSingleRef.current = true;
    activePoseIdxRef.current = idx;
    setActivePoseIdx(idx);
    setPoseProgress(0);
    setPhase('scanning');
    setGuidance(LIVE_POSES[idx].instruction);
    scanningRef.current = true;
    scheduleNextPoll(300);
  };

  const handleCompleteEnrollment = async () => {
    setPhase('saving');
    setSaveError('');
    setSaveProgress(15);

    let progressInterval = null;
    if (endpoints.progress) {
      progressInterval = setInterval(async () => {
        try {
          const p = await cloudApi.get(endpoints.progress);
          if (p && typeof p.progress === 'number') {
            setSaveProgress((prev) => Math.max(prev, p.progress));
          }
        } catch {
          // ignore transient poll errors
        }
      }, 300);
    }

    try {
      const result = await cloudApi.post(endpoints.complete, {});
      setSaveProgress(100);
      setPhase('done');
      stopCamera();
      onSuccess?.(result);
    } catch (err) {
      setSaveError(err?.message || 'Failed to generate Face ID embeddings.');
      setPhase('review');
    } finally {
      if (progressInterval) clearInterval(progressInterval);
    }
  };

  const currentPose = LIVE_POSES[activePoseIdx] || LIVE_POSES[0];
  const CurrentIcon = currentPose.icon;
  const capturedCount = Object.keys(capturedThumbs).length;
  const ringCircumference = 2 * Math.PI * 106;
  const ringOffset = ringCircumference * (1 - Math.max(0.04, Math.min(1, poseProgress)));

  return (
    <div className="space-y-3 sm:space-y-4">
      {/* Pose step pills */}
      <div className="grid grid-cols-5 gap-1 sm:gap-1.5">
        {LIVE_POSES.map((p, idx) => {
          const isCaptured = Boolean(capturedThumbs[p.id]);
          const isActive = phase === 'scanning' && activePoseIdx === idx;
          const IconComp = p.icon;
          return (
            <button
              key={p.id}
              type="button"
              disabled={phase !== 'review' && phase !== 'scanning'}
              onClick={() => phase === 'review' && handleRetakePose(idx)}
              className={`flex flex-col items-center justify-center py-2 px-1 min-h-[44px] rounded-xl border text-[10px] sm:text-[11px] font-bold transition-all ${
                isActive
                  ? 'border-indigo-500 bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 shadow-xs'
                  : isCaptured
                  ? 'border-emerald-300 dark:border-emerald-500/40 bg-emerald-50 dark:bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                  : 'border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900/60 text-slate-400'
              }`}
              title={phase === 'review' ? `Click to retake ${p.short}` : p.title}
            >
              {isCaptured && !isActive ? (
                <CheckCircle2 className="w-3.5 h-3.5 mb-0.5 text-emerald-500" />
              ) : (
                <IconComp className={`w-3.5 h-3.5 mb-0.5 ${isActive ? 'animate-pulse' : ''}`} />
              )}
              <span>{p.short}</span>
            </button>
          );
        })}
      </div>

      {/* Camera viewfinder — automatically portrait on mobile, landscape on desktop */}
      <div
        className={`relative w-full ${
          compact
            ? 'aspect-[3/4] sm:aspect-[4/3] max-h-[50dvh] sm:max-h-[310px]'
            : 'aspect-[3/4] sm:aspect-[4/3] max-h-[56dvh] sm:max-h-[380px]'
        } rounded-2xl overflow-hidden bg-slate-950 border border-slate-200 dark:border-slate-800 shadow-inner`}
      >
        <video
          ref={videoRef}
          autoPlay
          playsInline
          muted
          className="w-full h-full object-cover"
          style={{ transform: 'scaleX(-1)' }}
        />
        <canvas ref={canvasRef} className="hidden" />

        {/* Capture flash */}
        {flashPose && (
          <div className="absolute inset-0 bg-emerald-400/25 pointer-events-none transition-opacity duration-300" />
        )}

        {/* Face oval & live alignment guide overlay */}
        {(phase === 'ready' || phase === 'scanning') && (
          <div className="absolute inset-0 pointer-events-none flex items-center justify-center">
            <svg viewBox="0 0 260 260" className="w-56 h-56 sm:w-64 sm:h-64 drop-shadow">
              {/* Outer subtle guide */}
              <ellipse
                cx="130"
                cy="130"
                rx="82"
                ry="104"
                fill="none"
                stroke="rgba(255,255,255,0.28)"
                strokeWidth="3"
                strokeDasharray="6 6"
              />
              {/* Animated pose progress ring */}
              {phase === 'scanning' && (
                <circle
                  cx="130"
                  cy="130"
                  r="106"
                  fill="none"
                  stroke={holding || poseProgress >= 0.85 ? '#10b981' : '#6366f1'}
                  strokeWidth="5"
                  strokeLinecap="round"
                  strokeDasharray={ringCircumference}
                  strokeDashoffset={ringOffset}
                  transform="rotate(-90 130 130)"
                  style={{ transition: 'stroke-dashoffset 220ms ease, stroke 220ms ease' }}
                />
              )}
              {/* Target dot for directional guidance */}
              {phase === 'scanning' && (
                <circle
                  cx={130 + currentPose.targetX * 68}
                  cy={130 + currentPose.targetY * 68}
                  r="10"
                  fill="rgba(99, 102, 241, 0.25)"
                  stroke="#818cf8"
                  strokeWidth="2"
                />
              )}
              {/* Live head-tracking dot */}
              {phase === 'scanning' && faceDetected && (
                <circle
                  cx={130 + headPos.dx * 68}
                  cy={130 + headPos.dy * 68}
                  r="6"
                  fill="#34d399"
                  style={{ transition: 'cx 180ms ease-out, cy 180ms ease-out' }}
                />
              )}
            </svg>

            {/* Top prompt pill */}
            {phase === 'scanning' && (
              <div className="absolute top-3 left-1/2 -translate-x-1/2 px-3.5 py-1.5 rounded-full bg-slate-950/80 backdrop-blur-md border border-white/15 text-white flex items-center gap-2 shadow-lg">
                <CurrentIcon className="w-4 h-4 text-indigo-400 shrink-0" />
                <span className="text-xs font-bold whitespace-nowrap">
                  Step {activePoseIdx + 1}/{LIVE_POSES.length}: {currentPose.title}
                </span>
              </div>
            )}

            {/* Bottom guidance pill */}
            <div className="absolute bottom-3 left-1/2 -translate-x-1/2 max-w-[92%] px-3.5 py-1.5 rounded-xl bg-slate-950/80 backdrop-blur-md border border-white/10 text-center">
              <p className="text-xs font-medium text-slate-100">{guidance}</p>
            </div>
          </div>
        )}

        {/* Camera initializing */}
        {phase === 'init' && (
          <div className="absolute inset-0 bg-slate-950/80 flex flex-col items-center justify-center text-slate-300 gap-2">
            <div className="w-7 h-7 border-2 border-indigo-400 border-t-transparent rounded-full animate-spin" />
            <span className="text-xs font-semibold">Starting camera...</span>
          </div>
        )}

        {/* Camera error */}
        {phase === 'error' && (
          <div className="absolute inset-0 bg-slate-950/90 flex flex-col items-center justify-center p-6 text-center text-slate-200 gap-3">
            <VideoOff className="w-9 h-9 text-rose-400" />
            <p className="text-xs leading-relaxed max-w-sm text-slate-300">{cameraError}</p>
            <button
              type="button"
              onClick={startCamera}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-500 text-white"
            >
              <RefreshCw className="w-3.5 h-3.5" /> Retry Camera
            </button>
          </div>
        )}

        {/* Saving overlay */}
        {phase === 'saving' && (
          <div className="absolute inset-0 bg-slate-950/85 backdrop-blur-xs flex flex-col items-center justify-center p-6 text-center text-white gap-3">
            <Sparkles className="w-8 h-8 text-indigo-400 animate-pulse" />
            <div className="text-sm font-bold">Saving Face ID...</div>
            <div className="w-48 h-2 rounded-full bg-slate-800 overflow-hidden">
              <div
                className="h-full bg-indigo-500 transition-all duration-300"
                style={{ width: `${saveProgress}%` }}
              />
            </div>
          </div>
        )}

        {/* Done overlay */}
        {phase === 'done' && (
          <div className="absolute inset-0 bg-emerald-950/90 flex flex-col items-center justify-center p-6 text-center text-white gap-2">
            <CheckCircle2 className="w-11 h-11 text-emerald-400" />
            <div className="text-base font-extrabold">Face ID Registered</div>
          </div>
        )}
      </div>

      {/* Captured thumbnails strip (visible during scanning or review) */}
      {capturedCount > 0 && phase !== 'done' && (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-[11px] font-semibold text-slate-500">
            <span>Captured Angles ({capturedCount}/{LIVE_POSES.length})</span>
            {phase === 'review' && <span>Click any photo to retake</span>}
          </div>
          <div className="grid grid-cols-5 gap-2">
            {LIVE_POSES.map((p, idx) => {
              const thumb = capturedThumbs[p.id];
              return (
                <button
                  key={p.id}
                  type="button"
                  disabled={phase !== 'review'}
                  onClick={() => phase === 'review' && handleRetakePose(idx)}
                  className={`group relative aspect-[4/3] rounded-xl overflow-hidden border ${
                    thumb
                      ? 'border-emerald-400/60 bg-slate-900'
                      : 'border-dashed border-slate-300 dark:border-slate-700 bg-slate-100 dark:bg-slate-900/40'
                  }`}
                >
                  {thumb ? (
                    <>
                      <img src={thumb} alt={p.short} className="w-full h-full object-cover" />
                      {phase === 'review' && (
                        <div className="absolute inset-0 bg-slate-950/60 opacity-0 group-hover:opacity-100 transition-opacity flex items-center justify-center text-white">
                          <RotateCcw className="w-4 h-4" />
                        </div>
                      )}
                    </>
                  ) : (
                    <div className="w-full h-full flex items-center justify-center text-[10px] font-semibold text-slate-400">
                      {p.short}
                    </div>
                  )}
                  <span className="absolute bottom-0.5 left-1 px-1 rounded bg-slate-950/70 text-[9px] font-bold text-white">
                    {p.short}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {saveError && (
        <div className="px-3.5 py-2.5 rounded-xl bg-rose-50 dark:bg-rose-500/10 border border-rose-200 dark:border-rose-500/20 text-xs font-semibold text-rose-700 dark:text-rose-400">
          {saveError}
        </div>
      )}

      {/* Action footer — stacks cleanly on mobile with 44px touch targets */}
      <div className="flex flex-col-reverse sm:flex-row sm:items-center sm:justify-between gap-2 pt-1">
        <div className="flex flex-wrap items-center gap-2">
          {onCancel && phase !== 'saving' && (
            <button
              type="button"
              onClick={() => {
                stopCamera();
                onCancel();
              }}
              className="flex-1 sm:flex-none min-h-[44px] sm:min-h-0 px-3.5 py-2.5 sm:py-2 rounded-xl text-xs font-semibold text-slate-700 dark:text-slate-300 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700"
            >
              Cancel
            </button>
          )}
          {phase === 'scanning' && (
            <button
              type="button"
              onClick={handleManualCapture}
              disabled={manualBusy}
              className="flex-1 sm:flex-none min-h-[44px] sm:min-h-0 inline-flex items-center justify-center gap-1.5 px-3.5 py-2.5 sm:py-2 rounded-xl text-xs font-bold border border-indigo-300 dark:border-indigo-500/40 bg-indigo-50 dark:bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 disabled:opacity-50"
              title="Capture manually"
            >
              <Camera className="w-3.5 h-3.5" />
              <span>{manualBusy ? 'Capturing...' : 'Capture Manually'}</span>
            </button>
          )}
          {phase === 'review' && (
            <button
              type="button"
              onClick={startGuidedSession}
              className="flex-1 sm:flex-none min-h-[44px] sm:min-h-0 inline-flex items-center justify-center gap-1.5 px-3.5 py-2.5 sm:py-2 rounded-xl text-xs font-semibold border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800"
            >
              <RotateCcw className="w-3.5 h-3.5" /> Retake All
            </button>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {phase === 'ready' && (
            <button
              type="button"
              onClick={startGuidedSession}
              className="w-full sm:w-auto min-h-[44px] sm:min-h-0 inline-flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl text-xs font-bold text-white bg-indigo-600 hover:bg-indigo-700 shadow-sm"
            >
              <Camera className="w-4 h-4" />
              <span>Start Guided Capture</span>
            </button>
          )}

          {phase === 'scanning' && capturedThumbs.front && (
            <button
              type="button"
              onClick={() => {
                stopPolling();
                setPhase('review');
                setGuidance('Ready to save.');
              }}
              className="w-full sm:w-auto min-h-[40px] sm:min-h-0 px-3.5 py-2 rounded-xl text-xs font-bold text-slate-600 dark:text-slate-300 hover:text-indigo-600"
            >
              Finish Early ({capturedCount}/5)
            </button>
          )}

          {phase === 'review' && (
            <button
              type="button"
              onClick={handleCompleteEnrollment}
              disabled={!capturedThumbs.front}
              className="w-full sm:w-auto min-h-[44px] sm:min-h-0 inline-flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl text-xs font-bold text-white bg-emerald-600 hover:bg-emerald-700 disabled:opacity-40 shadow-sm"
            >
              <ShieldCheck className="w-4 h-4" />
              <span>Save &amp; Register Face ID</span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
