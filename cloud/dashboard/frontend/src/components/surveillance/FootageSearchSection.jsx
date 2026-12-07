import {
  ArrowRight,
  Bookmark,
  ChevronLeft,
  ChevronRight,
  Clock,
  Film,
  MapPin,
  Play,
  Radio,
  Search,
  X,
} from 'lucide-react';
import { formatDateTime } from '../../lib/cloudApi';
import { LiveCameraTile } from './LiveCameraTile';
import { formatSec } from './surveillanceUtils';

export function FootageSearchSection({
  allCameras,
  bookmarkedOnly,
  customEnd,
  customStart,
  footageRes,
  handleManualRecord,
  liveMatches,
  livePackets,
  loadingFootage,
  loadingLocations,
  navigate,
  quickLocations,
  recordingCameraId,
  searchCategory,
  searchDeviceId,
  selectedUser,
  selectedUserLocation,
  setActiveClip,
  setActiveClipOffset,
  setActiveTab,
  setBookmarkedOnly,
  setCustomEnd,
  setCustomStart,
  setHistoryCameraId,
  setSearchCategory,
  setSearchDeviceId,
  setSearchPage,
  setSelectedUser,
  setShowUserDropdown,
  setTimePreset,
  setUnknownOnly,
  setUserQuery,
  setWatchlistOnly,
  showOverlays,
  showUserDropdown,
  timePreset,
  unknownOnly,
  userPickerRes,
  userQuery,
  watchlistOnly,
}) {
  return (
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
  );
}
