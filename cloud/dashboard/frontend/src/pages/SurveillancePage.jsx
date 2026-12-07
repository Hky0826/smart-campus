import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Camera,
  Cpu,
  Plus,
  Users,
  Video,
} from 'lucide-react';
import { cloudApi } from '../lib/cloudApi';
import { useToast } from '../providers/ToastProvider';
import { ConfirmDialog } from '../components/ui/ConfirmDialog';
import { DevicePairingModal } from '../components/DevicePairingModal';
import { EvidenceVideoModal } from '../components/surveillance/EvidenceVideoModal';

import { isoRangeFromPreset, VALID_SECTIONS } from '../components/surveillance/surveillanceUtils';
import { LiveWallSection } from '../components/surveillance/LiveWallSection';
import { FootageSearchSection } from '../components/surveillance/FootageSearchSection';
import { HistoryTimelineSection } from '../components/surveillance/HistoryTimelineSection';
import { WatchlistSection } from '../components/surveillance/WatchlistSection';
import { CamerasFleetSection } from '../components/surveillance/CamerasFleetSection';
import { ProvisionCameraModal } from '../components/surveillance/ProvisionCameraModal';

export function SurveillancePage() {
  const { section } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();

  const activeTab = VALID_SECTIONS.has(section) ? section : 'live';
  const setActiveTab = (next) => navigate(`/dashboard/surveillance/${next}`);

  // Surveillance Camera & Hub provisioning, pairing & deletion state
  const [createCamOpen, setCreateCamOpen] = useState(false);
  const [newCamMode, setNewCamMode] = useState('STANDALONE'); // 'STANDALONE' | 'HUB' | 'HUB_CAMERA'
  const [newCamName, setNewCamName] = useState('');
  const [newCamNodeId, setNewCamNodeId] = useState('');
  const [newCamIp, setNewCamIp] = useState('');
  const [newCamParentHubId, setNewCamParentHubId] = useState('');
  const [newCamStreamSource, setNewCamStreamSource] = useState('');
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
  const surveillanceHubs = camerasData?.surveillance_hubs || [];
  const summary = camerasData?.summary || {
    total: 0,
    online: 0,
    surveillance_count: 0,
    access_control_count: 0,
    hub_count: 0,
    hubs_online: 0,
    total_on_screen: 0,
  };

  const openProvisionModal = (mode = 'STANDALONE', preselectedHubId = '') => {
    setNewCamMode(mode);
    setNewCamParentHubId(preselectedHubId || (surveillanceHubs[0]?.device_id || ''));
    setCreateCamOpen(true);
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
      const isHub = newCamMode === 'HUB';
      const isHubCamera = newCamMode === 'HUB_CAMERA';
      const payload = {
        device_name: newCamName.trim(),
        device_type: isHub ? 'SURVEILLANCE_HUB' : 'SURVEILLANCE_CAM',
        node_id: parseInt(newCamNodeId, 10),
        ip_address: isHubCamera ? null : (newCamIp.trim() || null),
        parent_device_id: isHubCamera ? newCamParentHubId : null,
        stream_source: isHubCamera ? newCamStreamSource.trim() : null,
        is_active: true,
      };
      const created = await cloudApi.post('/api/infra/devices', payload);
      toast.success(
        isHub
          ? `Provisioned processing hub ${created.device_name}.`
          : isHubCamera
            ? `Attached camera ${created.device_name} to hub.`
            : `Provisioned surveillance camera ${created.device_name}.`
      );
      if (!isHubCamera && (created.pairing_code || created.provisioned_secret)) {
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
      setNewCamStreamSource('');
      refetchCameras();
      refetchStorage();
      queryClient.invalidateQueries({ queryKey: ['devices'] });
    } catch (err) {
      toast.error(err.message || 'Failed to provision surveillance device.');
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
        <LiveWallSection accessControlCameras={accessControlCameras} allCameras={allCameras} focusedCameraId={focusedCameraId} gridClass={gridClass} gridCols={gridCols} handleManualRecord={handleManualRecord} jumpToUserFootage={jumpToUserFootage} liveCategory={liveCategory} livePackets={livePackets} liveRoster={liveRoster} loadingCameras={loadingCameras} navigate={navigate} recordingCameraId={recordingCameraId} setActiveTab={setActiveTab} setFocusedCameraId={setFocusedCameraId} setGridCols={setGridCols} setHistoryCameraId={setHistoryCameraId} setLiveCategory={setLiveCategory} setShowOverlays={setShowOverlays} showOverlays={showOverlays} surveillanceCameras={surveillanceCameras} wsConnected={wsConnected} />
      )}

      {activeTab === 'search' && (
        <FootageSearchSection allCameras={allCameras} bookmarkedOnly={bookmarkedOnly} customEnd={customEnd} customStart={customStart} footageRes={footageRes} handleManualRecord={handleManualRecord} liveMatches={liveMatches} livePackets={livePackets} loadingFootage={loadingFootage} loadingLocations={loadingLocations} navigate={navigate} quickLocations={quickLocations} recordingCameraId={recordingCameraId} searchCategory={searchCategory} searchDeviceId={searchDeviceId} selectedUser={selectedUser} selectedUserLocation={selectedUserLocation} setActiveClip={setActiveClip} setActiveClipOffset={setActiveClipOffset} setActiveTab={setActiveTab} setBookmarkedOnly={setBookmarkedOnly} setCustomEnd={setCustomEnd} setCustomStart={setCustomStart} setHistoryCameraId={setHistoryCameraId} setSearchCategory={setSearchCategory} setSearchDeviceId={setSearchDeviceId} setSearchPage={setSearchPage} setSelectedUser={setSelectedUser} setShowUserDropdown={setShowUserDropdown} setTimePreset={setTimePreset} setUnknownOnly={setUnknownOnly} setUserQuery={setUserQuery} setWatchlistOnly={setWatchlistOnly} showOverlays={showOverlays} showUserDropdown={showUserDropdown} timePreset={timePreset} unknownOnly={unknownOnly} userPickerRes={userPickerRes} userQuery={userQuery} watchlistOnly={watchlistOnly} />
      )}

      {activeTab === 'history' && (
        <HistoryTimelineSection accessControlCameras={accessControlCameras} historyCameraId={historyCameraId} historyDate={historyDate} historyHour={historyHour} historyView={historyView} jumpToUserFootage={jumpToUserFootage} loadingTimeline={loadingTimeline} setActiveClip={setActiveClip} setActiveClipOffset={setActiveClipOffset} setHistoryCameraId={setHistoryCameraId} setHistoryDate={setHistoryDate} setHistoryHour={setHistoryHour} setHistoryView={setHistoryView} surveillanceCameras={surveillanceCameras} timelineRes={timelineRes} />
      )}

      {activeTab === 'watchlist' && (
        <WatchlistSection handleAddWatchlist={handleAddWatchlist} handleRemoveWatchlist={handleRemoveWatchlist} jumpToUserFootage={jumpToUserFootage} loadingWatchlist={loadingWatchlist} setWlReason={setWlReason} setWlSelectedUser={setWlSelectedUser} setWlSeverity={setWlSeverity} setWlUserQuery={setWlUserQuery} watchlist={watchlist} wlReason={wlReason} wlSaving={wlSaving} wlSelectedUser={wlSelectedUser} wlSeverity={wlSeverity} wlUserPickerRes={wlUserPickerRes} wlUserQuery={wlUserQuery} />
      )}

      {activeTab === 'cameras' && (
        <CamerasFleetSection handleIssueCamPairingCode={handleIssueCamPairingCode} handlePurgeClips={handlePurgeClips} loadingStorage={loadingStorage} navigate={navigate} openProvisionModal={openProvisionModal} purgeResult={purgeResult} purging={purging} refetchCameras={refetchCameras} refetchStorage={refetchStorage} setActiveTab={setActiveTab} setCreateCamOpen={setCreateCamOpen} setDeleteCamTarget={setDeleteCamTarget} setHistoryCameraId={setHistoryCameraId} storageStats={storageStats} surveillanceCameras={surveillanceCameras} surveillanceHubs={surveillanceHubs} />
      )}

      {createCamOpen && (
        <ProvisionCameraModal campusNodes={campusNodes} handleCreateSurveillanceCamera={handleCreateSurveillanceCamera} newCamIp={newCamIp} newCamMode={newCamMode} newCamName={newCamName} newCamNodeId={newCamNodeId} newCamParentHubId={newCamParentHubId} newCamStreamSource={newCamStreamSource} savingCam={savingCam} setCreateCamOpen={setCreateCamOpen} setNewCamIp={setNewCamIp} setNewCamMode={setNewCamMode} setNewCamName={setNewCamName} setNewCamNodeId={setNewCamNodeId} setNewCamParentHubId={setNewCamParentHubId} setNewCamStreamSource={setNewCamStreamSource} surveillanceHubs={surveillanceHubs} />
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
