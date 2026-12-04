import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  ArrowRight,
  Bookmark,
  Camera,
  ChevronLeft,
  ChevronRight,
  Clock,
  Cpu,
  Eye,
  EyeOff,
  Film,
  MapPin,
  Play,
  Plus,
  QrCode,
  Radio,
  RefreshCw,
  Search,
  Trash2,
  User,
  Users,
  Video,
  X,
} from 'lucide-react';
import { cloudApi, formatDateTime } from '../lib/cloudApi';
import { useToast } from '../providers/ToastProvider';
import { StatusBadge } from '../components/ui/StatusBadge';
import { ConfirmDialog } from '../components/ui/ConfirmDialog';
import { DevicePairingModal } from '../components/DevicePairingModal';
import { LiveSecurityAlertsCard } from '../components/LiveSecurityAlertsCard';
import { LiveCameraTile } from '../components/surveillance/LiveCameraTile';
import { EvidenceVideoModal } from '../components/surveillance/EvidenceVideoModal';
import { ActivityTimelineBar } from '../components/surveillance/ActivityTimelineBar';

function formatBytes(bytes) {
  const b = Number(bytes) || 0;
  if (b < 1024) return `${b} B`;
  if (b < 1024 ** 2) return `${(b / 1024).toFixed(1)} KB`;
  if (b < 1024 ** 3) return `${(b / 1024 ** 2).toFixed(1)} MB`;
  return `${(b / 1024 ** 3).toFixed(2)} GB`;
}

function formatSec(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, '0')}`;
}

function isoRangeFromPreset(preset) {
  const now = new Date();
  let start = new Date(now);
  if (preset === '1h') start = new Date(now.getTime() - 3600 * 1000);
  else if (preset === '6h') start = new Date(now.getTime() - 6 * 3600 * 1000);
  else if (preset === 'today') start.setHours(0, 0, 0, 0);
  else if (preset === '7d') start = new Date(now.getTime() - 7 * 86400 * 1000);
  else if (preset === '30d') start = new Date(now.getTime() - 30 * 86400 * 1000);
  else return { start: '', end: '' };
  return { start: start.toISOString(), end: now.toISOString() };
}

const VALID_SECTIONS = new Set(['live', 'search', 'history', 'watchlist', 'cameras']);

export function SurveillancePage() {
  const { section } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();

  const activeTab = VALID_SECTIONS.has(section) ? section : 'live';
  const setActiveTab = (next) => navigate(`/dashboard/surveillance/${next}`);

  // Surveillance Camera provisioning, pairing & deletion state
  const [createCamOpen, setCreateCamOpen] = useState(false);
  const [newCamName, setNewCamName] = useState('');
  const [newCamNodeId, setNewCamNodeId] = useState('');
  const [newCamIp, setNewCamIp] = useState('');
  const [savingCam, setSavingCam] = useState(false);
  const [pairingDetails, setPairingDetails] = useState(null);
  const [deleteCamTarget, setDeleteCamTarget] = useState(null);

  // Live Wall state
  const [liveCategory, setLiveCategory] = useState('ALL'); // 'ALL' | 'SURVEILLANCE' | 'ACCESS_CONTROL'
  const [gridCols, setGridCols] = useState(2); // 1 | 2 | 3
  const [showOverlays, setShowOverlays] = useState(true);
  const [focusedCameraId, setFocusedCameraId] = useState(null);
  const [livePackets, setLivePackets] = useState({}); // device_id -> latest WS live_frame packet
  const [wsConnected, setWsConnected] = useState(false);
  const [recordingCameraId, setRecordingCameraId] = useState('');
  const wsRef = useRef(null);

  // Evidence Video Modal state
  const [activeClip, setActiveClip] = useState(null);
  const [activeClipOffset, setActiveClipOffset] = useState(0);

  // Person Footage Search state
  const [userQuery, setUserQuery] = useState('');
  const [selectedUser, setSelectedUser] = useState(null); // { user_id, full_name, email }
  const [showUserDropdown, setShowUserDropdown] = useState(false);
  const [unknownOnly, setUnknownOnly] = useState(false);
  const [timePreset, setTimePreset] = useState('7d'); // '1h' | '6h' | 'today' | '7d' | '30d' | 'custom' | 'all'
  const [customStart, setCustomStart] = useState('');
  const [customEnd, setCustomEnd] = useState('');
  const [searchDeviceId, setSearchDeviceId] = useState('');
  const [searchCategory, setSearchCategory] = useState('ALL');
  const [bookmarkedOnly, setBookmarkedOnly] = useState(false);
  const [watchlistOnly, setWatchlistOnly] = useState(false);
  const [searchPage, setSearchPage] = useState(1);

  // Camera History state
  const [historyCameraId, setHistoryCameraId] = useState('');
  const [historyDate, setHistoryDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [historyHour, setHistoryHour] = useState(null);
  const [historyView, setHistoryView] = useState('clips'); // 'clips' | 'sightings'

  // Watchlist form state
  const [wlUserQuery, setWlUserQuery] = useState('');
  const [wlSelectedUser, setWlSelectedUser] = useState(null);
  const [wlSeverity, setWlSeverity] = useState('HIGH');
  const [wlReason, setWlReason] = useState('');
  const [wlSaving, setWlSaving] = useState(false);

  // Storage purge state
  const [purgeResult, setPurgeResult] = useState(null);
  const [purging, setPurging] = useState(false);

  // 1. Cameras Fleet Query
  const { data: camerasData, isLoading: loadingCameras, refetch: refetchCameras } = useQuery({
    queryKey: ['surveillance-cameras'],
    queryFn: () => cloudApi.get('/api/surveillance/cameras'),
    refetchInterval: activeTab === 'live' ? 15_000 : 30_000,
  });

  const allCameras = camerasData?.cameras || [];
  const surveillanceCameras = camerasData?.surveillance_cameras || [];
  const accessControlCameras = camerasData?.access_control_cameras || [];
  const summary = camerasData?.summary || {
    total: 0,
    online: 0,
    surveillance_count: 0,
    access_control_count: 0,
    total_on_screen: 0,
  };

  // Default history camera selection when cameras load
  useEffect(() => {
    if (!historyCameraId && allCameras.length > 0) {
      setHistoryCameraId(allCameras[0].device_id);
    }
  }, [allCameras, historyCameraId]);

  // 2. User Autocomplete & Last-Known Locations (for Person Search & Live)
  const { data: userPickerRes } = useQuery({
    queryKey: ['surveillance-user-picker', userQuery],
    queryFn: () =>
      cloudApi.get(`/api/iam/users/paginated?page=1&page_size=10&q=${encodeURIComponent(userQuery.trim())}`),
    enabled: activeTab === 'search' && showUserDropdown,
    staleTime: 15_000,
  });

  const { data: lastKnownLocations = [], isLoading: loadingLocations } = useQuery({
    queryKey: ['surveillance-last-known-locations'],
    queryFn: () => cloudApi.get('/api/infra/last-known-locations?active_only=true'),
    enabled: activeTab === 'search',
    refetchInterval: activeTab === 'search' ? 15_000 : false,
    staleTime: 10_000,
  });

  const { data: wlUserPickerRes } = useQuery({
    queryKey: ['surveillance-wl-user-picker', wlUserQuery],
    queryFn: () =>
      cloudApi.get(`/api/iam/users/paginated?page=1&page_size=8&q=${encodeURIComponent(wlUserQuery.trim())}`),
    enabled: activeTab === 'watchlist' && wlUserQuery.trim().length > 0 && !wlSelectedUser,
    staleTime: 15_000,
  });

  // 3. Person Search & Live Sightings Query
  const computedRange = useMemo(() => {
    if (timePreset === 'custom') {
      const toIso = (val) => {
        if (!val) return '';
        const d = new Date(val);
        return Number.isNaN(d.getTime()) ? '' : d.toISOString();
      };
      return {
        start: toIso(customStart),
        end: toIso(customEnd),
      };
    }
    if (timePreset === 'all') return { start: '', end: '' };
    return isoRangeFromPreset(timePreset);
  }, [timePreset, customStart, customEnd]);

  const { data: footageRes, isLoading: loadingFootage, refetch: refetchFootage } = useQuery({
    queryKey: [
      'surveillance-footage-search',
      selectedUser?.user_id || null,
      unknownOnly,
      searchDeviceId,
      searchCategory,
      computedRange.start,
      computedRange.end,
      bookmarkedOnly,
      watchlistOnly,
      searchPage,
    ],
    queryFn: () =>
      cloudApi.get('/api/surveillance/search/footage', {
        user_id: selectedUser?.user_id,
        unknown_only: unknownOnly ? 'true' : '',
        device_id: searchDeviceId,
        camera_category: searchCategory,
        start_time: computedRange.start,
        end_time: computedRange.end,
        bookmarked_only: bookmarkedOnly ? 'true' : '',
        watchlist_only: watchlistOnly ? 'true' : '',
        page: searchPage,
        page_size: 12,
      }),
    enabled: activeTab === 'search',
    refetchInterval: activeTab === 'search' ? 10_000 : false,
  });

  const liveMatches = footageRes?.live_matches || [];

  const selectedUserLocation = useMemo(() => {
    if (!selectedUser) return null;
    return lastKnownLocations.find((loc) => loc.user_id === selectedUser.user_id) || null;
  }, [lastKnownLocations, selectedUser]);

  const quickLocations = useMemo(() => {
    const q = userQuery.trim().toLowerCase();
    const seenOnly = lastKnownLocations.filter((loc) => loc.last_seen || loc.last_known_location);
    if (!q) return seenOnly.slice(0, 6);
    return lastKnownLocations
      .filter(
        (loc) =>
          (loc.full_name || '').toLowerCase().includes(q) ||
          (loc.email || '').toLowerCase().includes(q) ||
          (loc.room_label || '').toLowerCase().includes(q) ||
          (loc.building_name || '').toLowerCase().includes(q)
      )
      .slice(0, 8);
  }, [lastKnownLocations, userQuery]);

  // 4. Live Wall & Search WebSocket subscription
  const visibleCameraIds = useMemo(() => {
    const list =
      liveCategory === 'SURVEILLANCE'
        ? surveillanceCameras
        : liveCategory === 'ACCESS_CONTROL'
          ? accessControlCameras
          : allCameras;
    return list.map((c) => c.device_id);
  }, [liveCategory, surveillanceCameras, accessControlCameras, allCameras]);

  const subscribedCameraIds = useMemo(() => {
    if (activeTab === 'live') return visibleCameraIds;
    if (activeTab === 'search') return liveMatches.map((m) => m.device_id);
    return [];
  }, [activeTab, visibleCameraIds, liveMatches]);

  const subscribedIdsKey = subscribedCameraIds.join(',');

  useEffect(() => {
    if ((activeTab !== 'live' && activeTab !== 'search') || subscribedCameraIds.length === 0) {
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      setWsConnected(false);
      return undefined;
    }

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${proto}//${window.location.host}/api/surveillance/ws/live`;
    const ws = new WebSocket(wsUrl);
    wsRef.current = ws;

    ws.onopen = () => {
      setWsConnected(true);
      ws.send(
        JSON.stringify({
          action: 'subscribe',
          device_ids: subscribedCameraIds,
          fps: activeTab === 'live' && gridCols === 1 ? 8 : 5,
          width: activeTab === 'live' && gridCols === 1 ? 960 : 640,
        })
      );
    };

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === 'live_frame' && msg.device_id) {
          setLivePackets((prev) => ({
            ...prev,
            [msg.device_id]: msg,
          }));
        }
      } catch {
        // ignore malformed packets
      }
    };

    ws.onclose = () => {
      setWsConnected(false);
    };

    return () => {
      try {
        ws.close();
      } catch {
        // ignore
      }
      if (wsRef.current === ws) wsRef.current = null;
    };
  }, [activeTab, subscribedIdsKey, gridCols]);

  // 5. Camera 24h History Query
  const { data: timelineRes, isLoading: loadingTimeline, refetch: refetchTimeline } = useQuery({
    queryKey: ['surveillance-camera-timeline', historyCameraId, historyDate, historyHour],
    queryFn: () =>
      cloudApi.get(`/api/surveillance/cameras/${historyCameraId}/timeline`, {
        date: historyDate,
        hour: historyHour !== null ? historyHour : '',
      }),
    enabled: activeTab === 'history' && Boolean(historyCameraId),
  });

  // 6. Watchlist Query
  const { data: watchlist = [], isLoading: loadingWatchlist, refetch: refetchWatchlist } = useQuery({
    queryKey: ['surveillance-watchlist'],
    queryFn: () => cloudApi.get('/api/surveillance/watchlist'),
    enabled: activeTab === 'watchlist',
  });

  // 7. Storage Stats & Nodes Query (for Cameras & Storage section)
  const { data: storageStats, isLoading: loadingStorage, refetch: refetchStorage } = useQuery({
    queryKey: ['surveillance-storage-stats'],
    queryFn: () => cloudApi.get('/api/surveillance/storage/stats'),
    enabled: activeTab === 'cameras',
  });

  const { data: campusNodes = [] } = useQuery({
    queryKey: ['ref-nodes'],
    queryFn: () => cloudApi.get('/api/refs/nodes'),
    enabled: createCamOpen,
    staleTime: 60_000,
  });

  const handleCreateSurveillanceCamera = async (e) => {
    e.preventDefault();
    setSavingCam(true);
    try {
      const created = await cloudApi.post('/api/infra/devices', {
        device_name: newCamName.trim(),
        device_type: 'SURVEILLANCE_CAM',
        node_id: parseInt(newCamNodeId, 10),
        ip_address: newCamIp.trim() || null,
        is_active: true,
      });
      toast.success(`Provisioned surveillance camera ${created.device_name}.`);
      if (created.pairing_code || created.provisioned_secret) {
        setPairingDetails({
          device_id: created.device_id,
          device_name: created.device_name,
          secret: created.provisioned_secret || '',
          pairing_code: created.pairing_code || '',
          pairing_expires_at: created.pairing_expires_at || '',
          pairing_qr_payload: created.pairing_qr_payload || '',
          pairing_qr_svg_data_uri: created.pairing_qr_svg_data_uri || '',
          paired: false,
        });
      }
      setCreateCamOpen(false);
      setNewCamName('');
      setNewCamNodeId('');
      setNewCamIp('');
      refetchCameras();
      refetchStorage();
      queryClient.invalidateQueries({ queryKey: ['devices'] });
    } catch (err) {
      toast.error(err.message || 'Failed to provision surveillance camera.');
    } finally {
      setSavingCam(false);
    }
  };

  const handleIssueCamPairingCode = async (cam) => {
    try {
      const res = await cloudApi.post(`/api/infra/devices/${cam.device_id}/pairing-code`, {});
      setPairingDetails({
        device_id: res.device_id,
        device_name: res.device_name,
        secret: '',
        pairing_code: res.pairing_code || '',
        pairing_expires_at: res.pairing_expires_at || '',
        pairing_qr_payload: res.pairing_qr_payload || '',
        pairing_qr_svg_data_uri: res.pairing_qr_svg_data_uri || '',
        paired: false,
      });
    } catch (err) {
      toast.error(err.message || 'Failed to generate pairing code.');
    }
  };

  const handleDeleteSurveillanceCamera = async () => {
    if (!deleteCamTarget) return;
    try {
      const res = await cloudApi.delete(`/api/infra/devices/${deleteCamTarget.device_id}`);
      toast.success(res.detail || 'Surveillance camera removed.');
      refetchCameras();
      refetchStorage();
      queryClient.invalidateQueries({ queryKey: ['devices'] });
    } catch (err) {
      toast.error(err.message || 'Failed to remove camera.');
    } finally {
      setDeleteCamTarget(null);
    }
  };

  // Derived On-Screen Roster for Live Wall
  const liveRoster = useMemo(() => {
    const scopeCameras = focusedCameraId
      ? allCameras.filter((c) => c.device_id === focusedCameraId)
      : allCameras;
    const people = [];
    for (const cam of scopeCameras) {
      const pkt = livePackets[cam.device_id];
      const list = pkt?.on_screen || cam.live?.on_screen || [];
      for (const p of list) {
        people.push({
          ...p,
          device_id: cam.device_id,
          device_name: cam.device_name,
          camera_category: cam.camera_category,
        });
      }
    }
    return people;
  }, [allCameras, focusedCameraId, livePackets]);

  const handleManualRecord = async (cam) => {
    setRecordingCameraId(cam.device_id);
    try {
      const res = await cloudApi.post(`/api/surveillance/cameras/${cam.device_id}/record`, {
        duration_seconds: 30,
      });
      if (res.dispatched) {
        toast.success(res.detail || `Recording 30s clip on ${cam.device_name}.`);
      } else {
        toast.error(res.detail || `${cam.device_name} is offline.`);
      }
    } catch (err) {
      toast.error(err.message || 'Failed to trigger recording.');
    } finally {
      setRecordingCameraId('');
    }
  };

  const jumpToUserFootage = (userId, fullName) => {
    setSelectedUser({ user_id: userId, full_name: fullName || `User #${userId}` });
    setUnknownOnly(false);
    setUserQuery(fullName || '');
    setSearchPage(1);
    setActiveTab('search');
  };

  const handleAddWatchlist = async (e) => {
    e.preventDefault();
    if (!wlSelectedUser || !wlReason.trim()) return;
    setWlSaving(true);
    try {
      await cloudApi.post('/api/surveillance/watchlist', {
        user_id: wlSelectedUser.user_id,
        severity: wlSeverity,
        reason: wlReason.trim(),
      });
      toast.success(`Added ${wlSelectedUser.full_name} to Surveillance Watchlist.`);
      setWlSelectedUser(null);
      setWlUserQuery('');
      setWlReason('');
      refetchWatchlist();
    } catch (err) {
      toast.error(err.message || 'Failed to add to watchlist.');
    } finally {
      setWlSaving(false);
    }
  };

  const handleRemoveWatchlist = async (watchlistId, name) => {
    try {
      await cloudApi.delete(`/api/surveillance/watchlist/${watchlistId}`);
      toast.success(`Removed ${name} from watchlist.`);
      refetchWatchlist();
    } catch (err) {
      toast.error(err.message || 'Failed to remove watchlist entry.');
    }
  };

  const handlePurgeClips = async (dryRun) => {
    setPurging(true);
    try {
      const res = await cloudApi.post('/api/surveillance/storage/purge', { dry_run: dryRun });
      setPurgeResult(res);
      if (!dryRun) {
        toast.success(`Purged ${res.deleted_count} expired clip(s), reclaiming ${formatBytes(res.reclaimed_bytes)}.`);
        refetchStorage();
      }
    } catch (err) {
      toast.error(err.message || 'Retention purge failed.');
    } finally {
      setPurging(false);
    }
  };

  const gridClass =
    gridCols === 1
      ? 'grid-cols-1'
      : gridCols === 3
        ? 'grid-cols-1 md:grid-cols-2 xl:grid-cols-3'
        : 'grid-cols-1 md:grid-cols-2';

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-extrabold text-slate-900 dark:text-slate-100 tracking-tight flex items-center gap-2.5">
            <Video className="w-6 h-6 text-indigo-600 dark:text-indigo-400" />
            {activeTab === 'live'
              ? 'Surveillance — Live Wall'
              : activeTab === 'search'
                ? 'Surveillance — Person Search & Live'
                : activeTab === 'history'
                  ? 'Surveillance — Camera History'
                  : activeTab === 'watchlist'
                    ? 'Surveillance — Watchlist & Alerts'
                    : 'Surveillance — Cameras & 90-Day Storage'}
          </h1>
          <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
            {activeTab === 'cameras'
              ? 'Provision and pair dedicated surveillance cameras, monitor storage usage, and run 90-day footage retention cleanup.'
              : 'Live multi-camera wall (Surveillance & Access Gates), last-known locations, live & recorded person search, and 24h camera history.'}
          </p>
        </div>

        {/* Summary KPI Chips & Quick Add Camera */}
        <div className="flex flex-wrap items-center gap-2">
          <div className="px-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-xs font-bold flex items-center gap-1.5">
            <span className="w-2 h-2 rounded-full bg-emerald-500" />
            {summary.online}/{summary.total} Online
          </div>
          <div className="px-3 py-1.5 rounded-xl border border-indigo-200 dark:border-indigo-500/30 bg-indigo-50/70 dark:bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 text-xs font-bold flex items-center gap-1.5">
            <Camera className="w-3.5 h-3.5" /> {summary.surveillance_count} Surveillance
          </div>
          <div className="px-3 py-1.5 rounded-xl border border-emerald-200 dark:border-emerald-500/30 bg-emerald-50/70 dark:bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 text-xs font-bold flex items-center gap-1.5">
            <Cpu className="w-3.5 h-3.5" /> {summary.access_control_count} Access Gates
          </div>
          {activeTab === 'cameras' ? (
            <button
              type="button"
              onClick={() => setCreateCamOpen(true)}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white shadow-xs"
            >
              <Plus className="w-3.5 h-3.5" /> Add Surveillance Camera
            </button>
          ) : (
            <div className="px-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-xs font-bold flex items-center gap-1.5">
              <Users className="w-3.5 h-3.5 text-indigo-500" /> {liveRoster.length} On Screen
            </div>
          )}
        </div>
      </div>

      {/* ==========================================
          TAB 1: LIVE WALL + ON-SCREEN ROSTER
          ========================================== */}
      {activeTab === 'live' && (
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
      )}

      {/* ==========================================
          TAB 2: PERSON FOOTAGE SEARCH & JOURNEY
          ========================================== */}
      {activeTab === 'search' && (
        <div className="space-y-5">
          {/* Search Controls Card */}
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 space-y-4">
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              {/* User Autocomplete */}
              <div className="relative">
                <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-1">
                  Search Person
                </label>
                <div className="relative">
                  <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
                  <input
                    type="text"
                    value={userQuery}
                    disabled={unknownOnly}
                    onFocus={() => setShowUserDropdown(true)}
                    onChange={(e) => {
                      setUserQuery(e.target.value);
                      if (selectedUser) setSelectedUser(null);
                      setShowUserDropdown(true);
                    }}
                    placeholder={unknownOnly ? 'Filtering unknown persons only' : 'Type name or email...'}
                    className="w-full pl-9 pr-8 py-2 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-xs disabled:opacity-50"
                  />
                  {(userQuery || selectedUser) && (
                    <button
                      type="button"
                      onClick={() => {
                        setUserQuery('');
                        setSelectedUser(null);
                        setSearchPage(1);
                      }}
                      className="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>

                {showUserDropdown && !unknownOnly && (userPickerRes?.items || []).length > 0 && (
                  <div className="absolute left-0 right-0 top-full mt-1 z-30 max-h-56 overflow-y-auto rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-xl divide-y divide-slate-100 dark:divide-slate-800">
                    {userPickerRes.items.map((u) => (
                      <button
                        key={u.user_id}
                        type="button"
                        onClick={() => {
                          setSelectedUser(u);
                          setUserQuery(u.full_name);
                          setShowUserDropdown(false);
                          setSearchPage(1);
                        }}
                        className="w-full px-3 py-2 text-left hover:bg-slate-50 dark:hover:bg-slate-800 flex items-center justify-between"
                      >
                        <div className="min-w-0">
                          <div className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">{u.full_name}</div>
                          <div className="text-[10px] font-mono text-slate-500 truncate">{u.email}</div>
                        </div>
                        <span className="text-[10px] font-bold text-indigo-600">Select</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* Camera Source Filter */}
              <div>
                <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-1">
                  Camera / Source
                </label>
                <div className="flex gap-2">
                  <select
                    value={searchCategory}
                    onChange={(e) => {
                      setSearchCategory(e.target.value);
                      setSearchPage(1);
                    }}
                    className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 px-2.5 py-2 text-xs font-semibold"
                  >
                    <option value="ALL">All Types</option>
                    <option value="SURVEILLANCE">Surveillance</option>
                    <option value="ACCESS_CONTROL">Access Gates</option>
                  </select>
                  <select
                    value={searchDeviceId}
                    onChange={(e) => {
                      setSearchDeviceId(e.target.value);
                      setSearchPage(1);
                    }}
                    className="flex-1 min-w-0 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 px-2.5 py-2 text-xs font-semibold"
                  >
                    <option value="">All Cameras</option>
                    {allCameras.map((c) => (
                      <option key={c.device_id} value={c.device_id}>
                        [{c.camera_category === 'SURVEILLANCE' ? 'Surv' : 'Gate'}] {c.device_name}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              {/* Time Window Presets */}
              <div>
                <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-1">
                  Time Range
                </label>
                <div className="flex flex-wrap gap-1">
                  {[
                    { id: '1h', label: '1h' },
                    { id: '6h', label: '6h' },
                    { id: 'today', label: 'Today' },
                    { id: '7d', label: '7d' },
                    { id: '30d', label: '30d' },
                    { id: 'all', label: 'All' },
                    { id: 'custom', label: 'Custom' },
                  ].map((p) => (
                    <button
                      key={p.id}
                      type="button"
                      onClick={() => {
                        setTimePreset(p.id);
                        setSearchPage(1);
                      }}
                      className={`px-2.5 py-1.5 rounded-lg text-xs font-bold transition-colors ${
                        timePreset === p.id
                          ? 'bg-indigo-600 text-white'
                          : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700'
                      }`}
                    >
                      {p.label}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {timePreset === 'custom' && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
                <div>
                  <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Start Date &amp; Time</label>
                  <input
                    type="datetime-local"
                    value={customStart}
                    onChange={(e) => {
                      setCustomStart(e.target.value);
                      setSearchPage(1);
                    }}
                    className="w-full rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 px-3 py-1.5 text-xs"
                  />
                </div>
                <div>
                  <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">End Date &amp; Time</label>
                  <input
                    type="datetime-local"
                    value={customEnd}
                    onChange={(e) => {
                      setCustomEnd(e.target.value);
                      setSearchPage(1);
                    }}
                    className="w-full rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 px-3 py-1.5 text-xs"
                  />
                </div>
              </div>
            )}

            {/* Quick Boolean Filters */}
            <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100 dark:border-slate-800">
              <div className="flex flex-wrap items-center gap-3 text-xs">
                <label className="inline-flex items-center gap-1.5 cursor-pointer font-semibold text-slate-700 dark:text-slate-300">
                  <input
                    type="checkbox"
                    checked={unknownOnly}
                    onChange={(e) => {
                      setUnknownOnly(e.target.checked);
                      if (e.target.checked) {
                        setSelectedUser(null);
                        setUserQuery('');
                      }
                      setSearchPage(1);
                    }}
                    className="rounded accent-indigo-600"
                  />
                  Unknown Persons Only
                </label>
                <label className="inline-flex items-center gap-1.5 cursor-pointer font-semibold text-slate-700 dark:text-slate-300">
                  <input
                    type="checkbox"
                    checked={bookmarkedOnly}
                    onChange={(e) => {
                      setBookmarkedOnly(e.target.checked);
                      setSearchPage(1);
                    }}
                    className="rounded accent-indigo-600"
                  />
                  Bookmarked Evidence Only
                </label>
                <label className="inline-flex items-center gap-1.5 cursor-pointer font-semibold text-slate-700 dark:text-slate-300">
                  <input
                    type="checkbox"
                    checked={watchlistOnly}
                    onChange={(e) => {
                      setWatchlistOnly(e.target.checked);
                      setSearchPage(1);
                    }}
                    className="rounded accent-indigo-600"
                  />
                  Watchlist Hits Only
                </label>
              </div>
              <span className="text-xs font-semibold text-slate-500">
                {liveMatches.length} live · {footageRes?.total ?? 0} recorded clip{(footageRes?.total ?? 0) === 1 ? '' : 's'}
              </span>
            </div>
          </div>

          {/* Simple Last Known Location Lookup */}
          {!unknownOnly && (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-emerald-600 dark:text-emerald-400">
                  <MapPin className="w-3.5 h-3.5" />
                  {selectedUser ? `Last Known Location — ${selectedUser.full_name}` : 'Last Known Locations (Quick Lookup)'}
                </div>
                {loadingLocations && <span className="text-[11px] text-slate-400">Refreshing...</span>}
              </div>

              {selectedUser ? (
                selectedUserLocation ? (
                  <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-200 dark:border-emerald-500/30 bg-emerald-50/60 dark:bg-emerald-500/10 px-4 py-3">
                    <div className="space-y-0.5">
                      <div className="text-sm font-bold text-slate-900 dark:text-slate-100">
                        {[
                          selectedUserLocation.building_name,
                          selectedUserLocation.floor_level != null ? `Floor ${selectedUserLocation.floor_level}` : null,
                          selectedUserLocation.room_label || (selectedUserLocation.last_known_location ? `Node #${selectedUserLocation.last_known_location}` : null),
                        ]
                          .filter(Boolean)
                          .join(' · ') || 'No location recorded yet'}
                      </div>
                      <div className="text-xs text-slate-500 dark:text-slate-400">
                        {selectedUserLocation.last_seen
                          ? `Last seen: ${formatDateTime(selectedUserLocation.last_seen)}`
                          : 'Not yet seen by any gate or camera'}
                      </div>
                    </div>
                    {liveMatches.length > 0 && (
                      <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-bold bg-rose-500/15 text-rose-600 dark:text-rose-400 border border-rose-500/30">
                        <Radio className="w-3 h-3 animate-pulse" /> On Live Camera Now ({liveMatches.length})
                      </span>
                    )}
                  </div>
                ) : (
                  <div className="text-xs text-slate-500">No location record found for this user.</div>
                )
              ) : quickLocations.length === 0 ? (
                <div className="text-xs text-slate-500">
                  No recent person sightings recorded yet. Type a name above to filter or select a person.
                </div>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
                  {quickLocations.map((loc) => {
                    const place =
                      [
                        loc.building_name,
                        loc.floor_level != null ? `F${loc.floor_level}` : null,
                        loc.room_label || (loc.last_known_location ? `Node #${loc.last_known_location}` : null),
                      ]
                        .filter(Boolean)
                        .join(' · ') || 'Unknown location';
                    return (
                      <button
                        key={loc.user_id}
                        type="button"
                        onClick={() => {
                          setSelectedUser({ user_id: loc.user_id, full_name: loc.full_name, email: loc.email });
                          setUserQuery(loc.full_name);
                          setShowUserDropdown(false);
                          setSearchPage(1);
                        }}
                        className="text-left rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 hover:border-indigo-500 px-3 py-2.5 transition-colors"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">{loc.full_name}</span>
                          <span className="text-[10px] font-semibold text-indigo-600 dark:text-indigo-400 shrink-0">Inspect</span>
                        </div>
                        <div className="text-[11px] text-emerald-700 dark:text-emerald-400 font-medium truncate mt-0.5">
                          {place}
                        </div>
                        <div className="text-[10px] text-slate-500 mt-0.5">
                          {loc.last_seen ? formatDateTime(loc.last_seen) : 'Never seen'}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )}

          {/* Live Now Matches (Access Gates & Surveillance) */}
          {liveMatches.length > 0 && (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-rose-600 dark:text-rose-400">
                  <Radio className="w-3.5 h-3.5 animate-pulse" />
                  Live Now — Access Gates &amp; Surveillance ({liveMatches.length})
                </div>
                <button
                  type="button"
                  onClick={() => navigate('/dashboard/surveillance/live')}
                  className="text-[11px] font-bold text-indigo-600 dark:text-indigo-400 hover:underline"
                >
                  Open Full Live Wall
                </button>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                {liveMatches.map((m) => {
                  const fullCam = allCameras.find((c) => c.device_id === m.device_id) || {
                    device_id: m.device_id,
                    device_name: m.device_name,
                    camera_category: m.camera_category,
                    is_online: m.is_online,
                    live: {
                      stream_online: m.is_online,
                      on_screen: m.matched_detections,
                      person_count: m.person_count,
                    },
                  };
                  return (
                    <LiveCameraTile
                      key={m.device_id}
                      camera={fullCam}
                      livePacket={livePackets[m.device_id]}
                      showOverlays={showOverlays}
                      recordingBusy={recordingCameraId === m.device_id}
                      onManualRecord={handleManualRecord}
                      onSelect={() => navigate('/dashboard/surveillance/live')}
                      onOpenHistory={(c) => {
                        setHistoryCameraId(c.device_id);
                        setActiveTab('history');
                      }}
                    />
                  );
                })}
              </div>
            </div>
          )}

          {/* Cross-Camera Journey Timeline (shown when searching a specific user and clips exist) */}
          {selectedUser && (footageRes?.journey || []).length > 0 && (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 space-y-2.5">
              <div className="text-xs font-bold uppercase tracking-wider text-indigo-600 dark:text-indigo-400">
                Cross-Camera Journey — {selectedUser.full_name}
              </div>
              <div className="flex items-center gap-2 overflow-x-auto pb-1 scrollbar-thin">
                {footageRes.journey.map((stop, idx) => {
                  const fullClip = (footageRes.items || []).find((c) => c.clip_id === stop.clip_id);
                  return (
                    <div key={`${stop.clip_id}-${idx}`} className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        onClick={() => {
                          if (fullClip) {
                            setActiveClip(fullClip);
                            setActiveClipOffset(stop.offset_sec || 0);
                          }
                        }}
                        className="px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 hover:border-indigo-500 text-left transition-colors"
                      >
                        <div className="text-xs font-bold text-slate-900 dark:text-slate-100">{stop.device_name}</div>
                        <div className="text-[10px] text-slate-500 mt-0.5">
                          {formatDateTime(stop.seen_at)} · Jump {formatSec(stop.offset_sec)}
                        </div>
                      </button>
                      {idx < footageRes.journey.length - 1 && (
                        <ArrowRight className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* Footage Grid */}
          {loadingFootage ? (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-14 text-center text-sm text-slate-500">
              Searching recorded footage...
            </div>
          ) : (footageRes?.items || []).length === 0 ? (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-12 text-center space-y-2">
              <Film className="w-8 h-8 text-slate-400 mx-auto" />
              <p className="text-sm font-bold text-slate-700 dark:text-slate-200">No video clips match your search</p>
              <p className="text-xs text-slate-500">
                Try widening the time range or clearing camera/user filters. Continuous 60-second clips appear here as cameras upload them.
              </p>
            </div>
          ) : (
            <>
              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                {footageRes.items.map((clip) => (
                  <div
                    key={clip.clip_id}
                    onClick={() => {
                      setActiveClip(clip);
                      setActiveClipOffset(clip.matched_offset_sec || 0);
                    }}
                    className="group rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 overflow-hidden hover:border-indigo-500 transition-all cursor-pointer flex flex-col"
                  >
                    <div className="relative aspect-video bg-slate-900 flex items-center justify-center overflow-hidden">
                      {clip.thumbnail_url ? (
                        <img
                          src={clip.thumbnail_url}
                          alt={`Clip #${clip.clip_id}`}
                          className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
                        />
                      ) : (
                        <Film className="w-8 h-8 text-slate-600" />
                      )}
                      <div className="absolute inset-0 bg-slate-950/30 opacity-0 group-hover:opacity-100 transition-opacity flex items-center justify-center">
                        <div className="w-11 h-11 rounded-full bg-indigo-600 text-white flex items-center justify-center shadow-lg">
                          <Play className="w-5 h-5 fill-current ml-0.5" />
                        </div>
                      </div>
                      <div className="absolute top-2 left-2 flex gap-1">
                        <span
                          className={`px-2 py-0.5 rounded-md text-[10px] font-bold text-white ${
                            clip.camera_category === 'SURVEILLANCE' ? 'bg-indigo-600/90' : 'bg-emerald-600/90'
                          }`}
                        >
                          {clip.camera_category === 'SURVEILLANCE' ? 'Surveillance' : 'Access Gate'}
                        </span>
                        {clip.has_watchlist_hit && (
                          <span className="px-2 py-0.5 rounded-md text-[10px] font-bold bg-red-600 text-white">
                            Watchlist
                          </span>
                        )}
                      </div>
                      <div className="absolute bottom-2 right-2 px-2 py-0.5 rounded-md bg-slate-950/80 text-white text-[10px] font-mono font-bold">
                        {formatSec(clip.duration_seconds)}
                      </div>
                      {clip.is_bookmarked && (
                        <div className="absolute top-2 right-2 p-1 rounded-md bg-amber-500 text-slate-950">
                          <Bookmark className="w-3 h-3 fill-current" />
                        </div>
                      )}
                    </div>

                    <div className="p-3.5 space-y-2 flex-1 flex flex-col justify-between">
                      <div>
                        <div className="text-xs font-extrabold text-slate-900 dark:text-slate-100 truncate">
                          {clip.device_name}
                        </div>
                        <div className="text-[11px] text-slate-500 mt-0.5">
                          {formatDateTime(clip.start_time)}
                        </div>
                      </div>

                      <div className="flex items-center justify-between gap-2 pt-2 border-t border-slate-100 dark:border-slate-800 text-[11px]">
                        <span className="text-slate-500 font-semibold">
                          {clip.person_count} person{clip.person_count === 1 ? '' : 's'}
                        </span>
                        {(selectedUser || unknownOnly) && (
                          <span className="inline-flex items-center gap-1 font-bold text-indigo-600 dark:text-indigo-400">
                            <Clock className="w-3 h-3" /> Enters {formatSec(clip.matched_offset_sec)}
                          </span>
                        )}
                      </div>
                    </div>
                  </div>
                ))}
              </div>

              {footageRes.total_pages > 1 && (
                <div className="flex items-center justify-between pt-2 text-xs text-slate-500">
                  <span>
                    Page {footageRes.page} of {footageRes.total_pages} ({footageRes.total} clips)
                  </span>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      disabled={footageRes.page <= 1}
                      onClick={() => setSearchPage((p) => Math.max(1, p - 1))}
                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-800 font-bold disabled:opacity-40"
                    >
                      <ChevronLeft className="w-3.5 h-3.5" /> Prev
                    </button>
                    <button
                      type="button"
                      disabled={footageRes.page >= footageRes.total_pages}
                      onClick={() => setSearchPage((p) => p + 1)}
                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-800 font-bold disabled:opacity-40"
                    >
                      Next <ChevronRight className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      )}

      {/* ==========================================
          TAB 3: CAMERA 24H HISTORY & PLAYBACK
          ========================================== */}
      {activeTab === 'history' && (
        <div className="space-y-5">
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2.5">
                <select
                  value={historyCameraId}
                  onChange={(e) => {
                    setHistoryCameraId(e.target.value);
                    setHistoryHour(null);
                  }}
                  className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 px-3 py-2 text-xs font-bold"
                >
                  {surveillanceCameras.length > 0 && (
                    <optgroup label="Surveillance Cameras">
                      {surveillanceCameras.map((c) => (
                        <option key={c.device_id} value={c.device_id}>
                          {c.device_name} ({c.device_id})
                        </option>
                      ))}
                    </optgroup>
                  )}
                  {accessControlCameras.length > 0 && (
                    <optgroup label="Access Control Gates & Kiosks">
                      {accessControlCameras.map((c) => (
                        <option key={c.device_id} value={c.device_id}>
                          {c.device_name} ({c.device_id})
                        </option>
                      ))}
                    </optgroup>
                  )}
                </select>

                <input
                  type="date"
                  value={historyDate}
                  onChange={(e) => {
                    setHistoryDate(e.target.value);
                    setHistoryHour(null);
                  }}
                  className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 px-3 py-2 text-xs font-bold"
                />
              </div>

              <div className="inline-flex rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 p-0.5">
                <button
                  type="button"
                  onClick={() => setHistoryView('clips')}
                  className={`px-3 py-1 rounded-lg text-xs font-bold ${
                    historyView === 'clips'
                      ? 'bg-white dark:bg-slate-800 text-indigo-600 dark:text-indigo-400 shadow-xs'
                      : 'text-slate-500'
                  }`}
                >
                  Video Clips ({(timelineRes?.clips || []).length})
                </button>
                <button
                  type="button"
                  onClick={() => setHistoryView('sightings')}
                  className={`px-3 py-1 rounded-lg text-xs font-bold ${
                    historyView === 'sightings'
                      ? 'bg-white dark:bg-slate-800 text-indigo-600 dark:text-indigo-400 shadow-xs'
                      : 'text-slate-500'
                  }`}
                >
                  Sighting Snapshots ({(timelineRes?.sightings || []).length})
                </button>
              </div>
            </div>

            <ActivityTimelineBar
              hours={timelineRes?.hours || []}
              selectedHour={historyHour}
              onSelectHour={setHistoryHour}
            />
          </div>

          {loadingTimeline ? (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-12 text-center text-sm text-slate-500">
              Loading camera history...
            </div>
          ) : historyView === 'clips' ? (
            (timelineRes?.clips || []).length === 0 ? (
              <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-10 text-center text-xs text-slate-500">
                No recorded clips for this camera on {historyDate}
                {historyHour !== null ? ` at ${String(historyHour).padStart(2, '0')}:00` : ''}.
              </div>
            ) : (
              <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl divide-y divide-slate-100 dark:divide-slate-800 overflow-hidden">
                {timelineRes.clips.map((clip) => (
                  <div
                    key={clip.clip_id}
                    className="p-3.5 flex flex-wrap items-center justify-between gap-3 hover:bg-slate-50/70 dark:hover:bg-slate-800/30"
                  >
                    <div className="flex items-center gap-3 min-w-0">
                      <button
                        type="button"
                        onClick={() => {
                          setActiveClip(clip);
                          setActiveClipOffset(0);
                        }}
                        className="w-10 h-10 rounded-xl bg-indigo-50 dark:bg-indigo-500/15 text-indigo-600 dark:text-indigo-400 flex items-center justify-center shrink-0 hover:bg-indigo-600 hover:text-white transition-colors"
                      >
                        <Play className="w-4 h-4 fill-current ml-0.5" />
                      </button>
                      <div className="min-w-0">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-xs font-extrabold text-slate-900 dark:text-slate-100">
                            {formatDateTime(clip.start_time)}
                          </span>
                          <StatusBadge variant="neutral">{formatSec(clip.duration_seconds)}</StatusBadge>
                          <StatusBadge variant="info">{clip.trigger_type}</StatusBadge>
                          {clip.has_watchlist_hit && <StatusBadge variant="danger">Watchlist</StatusBadge>}
                          {clip.is_bookmarked && <StatusBadge variant="warning">Bookmarked</StatusBadge>}
                        </div>
                        <div className="text-[11px] text-slate-500 mt-0.5 truncate">
                          {clip.person_count} detected ·{' '}
                          {(clip.appearances || []).length > 0
                            ? clip.appearances.map((a) => a.full_name).join(', ')
                            : 'Empty scene (continuous recording)'}
                        </div>
                      </div>
                    </div>

                    <button
                      type="button"
                      onClick={() => {
                        setActiveClip(clip);
                        setActiveClipOffset(0);
                      }}
                      className="px-3 py-1.5 rounded-xl text-xs font-bold border border-slate-200 dark:border-slate-700 hover:border-indigo-500 hover:text-indigo-600"
                    >
                      Play Clip
                    </button>
                  </div>
                ))}
              </div>
            )
          ) : (timelineRes?.sightings || []).length === 0 ? (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-10 text-center text-xs text-slate-500">
              No sighting snapshots recorded for this date/hour.
            </div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
              {timelineRes.sightings.map((s) => (
                <div
                  key={s.log_id}
                  className="p-3 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex items-center gap-3"
                >
                  {s.image_url ? (
                    <img
                      src={s.image_url}
                      alt={s.full_name}
                      className="w-14 h-14 rounded-xl object-cover shrink-0 border border-slate-200 dark:border-slate-700"
                    />
                  ) : (
                    <div className="w-14 h-14 rounded-xl bg-slate-100 dark:bg-slate-800 flex items-center justify-center shrink-0">
                      <User className="w-5 h-5 text-slate-400" />
                    </div>
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">{s.full_name}</div>
                    <div className="text-[11px] text-slate-500">{formatDateTime(s.timestamp)}</div>
                    <div className="flex items-center gap-1.5 mt-1">
                      <StatusBadge variant={s.recognition_status === 'RECOGNIZED' ? 'success' : 'warning'}>
                        {s.recognition_status}
                      </StatusBadge>
                      {s.user_id && (
                        <button
                          type="button"
                          onClick={() => jumpToUserFootage(s.user_id, s.full_name)}
                          className="text-[10px] font-bold text-indigo-600 hover:underline"
                        >
                          Footage →
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* ==========================================
          TAB 4: WATCHLIST & ALERTS
          ========================================== */}
      {activeTab === 'watchlist' && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
          {/* Watchlist Management */}
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 space-y-4 self-start">
            <div className="flex items-center justify-between">
              <div>
                <h2 className="text-base font-extrabold text-slate-900 dark:text-slate-100 flex items-center gap-2">
                  <AlertTriangle className="w-4 h-4 text-red-500" /> Surveillance Watchlist
                </h2>
                <p className="text-xs text-slate-500 mt-0.5">
                  Flagged users immediately trigger high-priority alerts when spotted on any camera.
                </p>
              </div>
              <StatusBadge variant="danger">{watchlist.length} Flagged</StatusBadge>
            </div>

            <form onSubmit={handleAddWatchlist} className="space-y-3 p-3.5 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
              <div className="relative">
                <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Select User to Flag</label>
                {wlSelectedUser ? (
                  <div className="flex items-center justify-between px-3 py-2 rounded-xl border border-indigo-300 dark:border-indigo-500/40 bg-indigo-50/50 dark:bg-indigo-500/10 text-xs font-bold">
                    <span>{wlSelectedUser.full_name} ({wlSelectedUser.email})</span>
                    <button type="button" onClick={() => setWlSelectedUser(null)} className="text-slate-400 hover:text-red-500">
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                ) : (
                  <>
                    <input
                      type="text"
                      value={wlUserQuery}
                      onChange={(e) => setWlUserQuery(e.target.value)}
                      placeholder="Search user name or email..."
                      className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-xs"
                    />
                    {(wlUserPickerRes?.items || []).length > 0 && wlUserQuery.trim() && (
                      <div className="mt-1 max-h-40 overflow-y-auto rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 divide-y divide-slate-100 dark:divide-slate-800">
                        {wlUserPickerRes.items.map((u) => (
                          <button
                            key={u.user_id}
                            type="button"
                            onClick={() => {
                              setWlSelectedUser(u);
                              setWlUserQuery('');
                            }}
                            className="w-full px-3 py-2 text-left text-xs hover:bg-slate-50 dark:hover:bg-slate-800 flex justify-between"
                          >
                            <span className="font-bold">{u.full_name}</span>
                            <span className="text-slate-400 font-mono text-[10px]">{u.email}</span>
                          </button>
                        ))}
                      </div>
                    )}
                  </>
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                <select
                  value={wlSeverity}
                  onChange={(e) => setWlSeverity(e.target.value)}
                  className="rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 px-3 py-2 text-xs font-bold"
                >
                  <option value="MEDIUM">MEDIUM</option>
                  <option value="HIGH">HIGH</option>
                  <option value="CRITICAL">CRITICAL</option>
                </select>
                <input
                  type="text"
                  required
                  value={wlReason}
                  onChange={(e) => setWlReason(e.target.value)}
                  placeholder="Reason (e.g. Suspended access / Security watch)"
                  className="sm:col-span-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 px-3 py-2 text-xs"
                />
              </div>

              <button
                type="submit"
                disabled={!wlSelectedUser || !wlReason.trim() || wlSaving}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-red-600 hover:bg-red-700 text-white disabled:opacity-40"
              >
                <Plus className="w-3.5 h-3.5" /> {wlSaving ? 'Adding...' : 'Add to Watchlist'}
              </button>
            </form>

            {loadingWatchlist ? (
              <p className="text-xs text-slate-400 text-center py-6">Loading watchlist...</p>
            ) : watchlist.length === 0 ? (
              <p className="text-xs text-slate-400 text-center py-6">No individuals currently on the surveillance watchlist.</p>
            ) : (
              <div className="divide-y divide-slate-100 dark:divide-slate-800 border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden">
                {watchlist.map((w) => (
                  <div key={w.watchlist_id} className="p-3 flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-extrabold text-slate-900 dark:text-slate-100 truncate">
                          {w.full_name}
                        </span>
                        <StatusBadge variant={w.severity === 'CRITICAL' ? 'danger' : 'warning'}>
                          {w.severity}
                        </StatusBadge>
                      </div>
                      <div className="text-[11px] text-slate-500 mt-0.5">{w.reason}</div>
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        onClick={() => jumpToUserFootage(w.user_id, w.full_name)}
                        className="px-2.5 py-1 rounded-lg text-[11px] font-bold bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300"
                      >
                        Footage
                      </button>
                      <button
                        type="button"
                        onClick={() => handleRemoveWatchlist(w.watchlist_id, w.full_name)}
                        className="p-1.5 rounded-lg text-slate-400 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-500/10"
                        title="Remove from watchlist"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Live Security Alerts Feed */}
          <div>
            <LiveSecurityAlertsCard />
          </div>
        </div>
      )}

      {/* ==========================================
          TAB 5: SURVEILLANCE CAMERAS & 90-DAY STORAGE
          ========================================== */}
      {activeTab === 'cameras' && (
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
                      <td colSpan={6} className="py-8 text-center text-slate-400">
                        Loading surveillance cameras...
                      </td>
                    </tr>
                  ) : surveillanceCameras.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="py-10 text-center space-y-2">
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
                            <button
                              type="button"
                              onClick={() => handleIssueCamPairingCode(cam)}
                              title="Pair / Show QR Code"
                              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-bold bg-amber-500/15 text-amber-700 dark:text-amber-300 hover:bg-amber-500/25"
                            >
                              <QrCode className="w-3 h-3" /> Pair
                            </button>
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
      )}

      {/* Provision Surveillance Camera Modal */}
      {createCamOpen && (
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
      )}

      <DevicePairingModal
        details={pairingDetails}
        onClose={() => setPairingDetails(null)}
        onPaired={() => {
          refetchCameras();
          refetchStorage();
        }}
      />

      <ConfirmDialog
        open={Boolean(deleteCamTarget)}
        title="Remove Surveillance Camera"
        message={`Remove surveillance camera "${deleteCamTarget?.device_name}"? If recordings or logs reference it, it will be deactivated instead.`}
        confirmLabel="Remove"
        onConfirm={handleDeleteSurveillanceCamera}
        onCancel={() => setDeleteCamTarget(null)}
      />

      {/* Evidence Video Modal */}
      <EvidenceVideoModal
        clip={activeClip}
        initialOffsetSec={activeClipOffset}
        onClose={() => setActiveClip(null)}
        onUpdated={(updated) => {
          setActiveClip(updated);
          refetchFootage();
          refetchTimeline();
          queryClient.invalidateQueries({ queryKey: ['surveillance-storage-stats'] });
        }}
        onSelectUser={jumpToUserFootage}
      />
    </div>
  );
}
