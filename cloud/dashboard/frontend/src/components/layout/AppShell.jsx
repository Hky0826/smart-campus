import { useEffect, useMemo, useState } from 'react';
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import {
  Activity,
  BookOpen,
  Calendar,
  CalendarClock,
  Camera,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ClipboardList,
  Cpu,
  GraduationCap,
  Grid3x3,
  History,
  KeyRound,
  LayoutDashboard,
  LogOut,
  Map,
  Menu,
  MessageSquare,
  Moon,
  Pin,
  ScanFace,
  Search,
  Shield,
  ShieldAlert,
  Sun,
  Users,
  Video,
  Volume2,
} from 'lucide-react';
import { useAuthSession } from '../../providers/AuthProvider';
import { useTheme } from '../../providers/ThemeProvider';
import { ErrorBoundary } from '../ui/ErrorBoundary';
import { CommandPalette } from './CommandPalette';

const OVERVIEW_ITEM = {
  to: '/dashboard/overview',
  label: 'Overview',
  icon: LayoutDashboard,
  module: 'overview',
};

const NAV_GROUPS = [
  {
    id: 'identity',
    title: 'Identity & Access',
    items: [
      { to: '/dashboard/users', label: 'Users Directory', icon: Users, module: 'iam' },
      { to: '/dashboard/face-id', label: 'Face ID', icon: ScanFace, module: 'iam' },
      { to: '/dashboard/roles', label: 'Access Roles', icon: Shield, module: 'iam' },
    ],
  },
  {
    id: 'access_control',
    title: 'Access Control',
    items: [
      { to: '/dashboard/devices', label: 'Edge Devices', icon: Cpu, module: 'infra' },
      { to: '/dashboard/rbac-matrix', label: 'RBAC Matrix', icon: Grid3x3, module: 'infra' },
      { to: '/dashboard/mapping', label: 'Campus Map', icon: Map, module: 'mapping' },
      { to: '/dashboard/access-logs', label: 'Access Logs', icon: Activity, module: 'infra' },
      { to: '/dashboard/sessions', label: 'Active Sessions', icon: KeyRound, module: 'infra' },
      { to: '/dashboard/audit-trail', label: 'Audit Trail', icon: ClipboardList, module: 'infra' },
    ],
  },
  {
    id: 'surveillance',
    title: 'Surveillance',
    items: [
      { to: '/dashboard/surveillance/live', label: 'Live Wall', icon: Video, module: 'infra' },
      { to: '/dashboard/surveillance/search', label: 'Person Search & Live', icon: Search, module: 'infra' },
      { to: '/dashboard/surveillance/history', label: 'Camera History', icon: History, module: 'infra' },
      { to: '/dashboard/surveillance/watchlist', label: 'Watchlist & Alerts', icon: ShieldAlert, module: 'infra' },
      { to: '/dashboard/surveillance/cameras', label: 'Surveillance Cameras', icon: Camera, module: 'infra' },
    ],
  },
  {
    id: 'knowledge',
    title: 'Knowledge & Campus',
    items: [
      { to: '/dashboard/documents', label: 'Documents', icon: BookOpen, module: 'rag' },
      { to: '/dashboard/chatbot-logs', label: 'Chatbot Logs', icon: MessageSquare, module: 'rag' },
      { to: '/dashboard/speech-config', label: 'Speech & Acronyms', icon: Volume2, module: 'rag' },
      { to: '/dashboard/academics', label: 'Academics', icon: Calendar, module: 'academics' },
      { to: '/dashboard/appointments', label: 'Appointments', icon: CalendarClock, module: 'academics' },
    ],
  },
];

const OPEN_GROUPS_STORAGE_KEY = 'sc_sidebar_open_groups';
const PINNED_STORAGE_KEY = 'sc_sidebar_pinned';

function readStoredOpenGroups() {
  try {
    const raw = localStorage.getItem(OPEN_GROUPS_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object') return parsed;
    }
  } catch {
    // ignore storage errors
  }
  return { identity: true, access_control: true, surveillance: true, knowledge: false };
}

function readStoredPinned() {
  try {
    const raw = localStorage.getItem(PINNED_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) return parsed;
    }
  } catch {
    // ignore storage errors
  }
  return [];
}

export function AppShell() {
  const { admin, logout, canAccess } = useAuthSession();
  const { theme, toggleTheme } = useTheme();
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [cmdOpen, setCmdOpen] = useState(false);
  const [openGroups, setOpenGroups] = useState(readStoredOpenGroups);
  const [pinnedRoutes, setPinnedRoutes] = useState(readStoredPinned);
  const location = useLocation();
  const navigate = useNavigate();

  useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname]);

  // Auto-expand the accordion group containing the active route
  useEffect(() => {
    const activeGroup = NAV_GROUPS.find((g) =>
      g.items.some((item) => location.pathname === item.to || location.pathname.startsWith(`${item.to}/`))
    );
    if (activeGroup) {
      setOpenGroups((prev) => {
        if (prev[activeGroup.id]) return prev;
        const next = { ...prev, [activeGroup.id]: true };
        try {
          localStorage.setItem(OPEN_GROUPS_STORAGE_KEY, JSON.stringify(next));
        } catch {
          // ignore
        }
        return next;
      });
    }
  }, [location.pathname]);

  useEffect(() => {
    const onKey = (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setCmdOpen((prev) => !prev);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const toggleGroup = (groupId) => {
    setOpenGroups((prev) => {
      const next = { ...prev, [groupId]: !prev[groupId] };
      try {
        localStorage.setItem(OPEN_GROUPS_STORAGE_KEY, JSON.stringify(next));
      } catch {
        // ignore
      }
      return next;
    });
  };

  const togglePin = (routeTo) => {
    setPinnedRoutes((prev) => {
      const next = prev.includes(routeTo)
        ? prev.filter((r) => r !== routeTo)
        : [...prev, routeTo];
      try {
        localStorage.setItem(PINNED_STORAGE_KEY, JSON.stringify(next));
      } catch {
        // ignore
      }
      return next;
    });
  };

  const allNavItemsByRoute = useMemo(() => {
    const map = {};
    for (const g of NAV_GROUPS) {
      for (const item of g.items) {
        map[item.to] = item;
      }
    }
    return map;
  }, []);

  const pinnedItems = useMemo(
    () =>
      pinnedRoutes
        .map((r) => allNavItemsByRoute[r])
        .filter((item) => item && canAccess(item.module)),
    [pinnedRoutes, allNavItemsByRoute, canAccess]
  );

  const initials = (admin?.full_name || 'AD')
    .split(' ')
    .map((w) => w[0])
    .slice(0, 2)
    .join('')
    .toUpperCase();

  const pathSegments = location.pathname
    .replace(/^\/dashboard\/?/, '')
    .split('/')
    .filter(Boolean);

  const isMapFullBleed = location.pathname.startsWith('/dashboard/mapping');

  const renderNavItem = (item, { pinnable = true } = {}) => {
    const IconComp = item.icon;
    const isPinned = pinnedRoutes.includes(item.to);

    if (collapsed) {
      return (
        <NavLink
          key={item.to}
          to={item.to}
          title={item.label}
          className={({ isActive }) =>
            `flex items-center justify-center px-3 py-2 rounded-xl text-sm font-semibold transition-colors ${
              isActive
                ? 'bg-indigo-50 text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-300'
                : 'text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800/70 hover:text-slate-900 dark:hover:text-slate-100'
            }`
          }
        >
          <IconComp className="w-4 h-4 shrink-0" />
        </NavLink>
      );
    }

    return (
      <div key={item.to} className="group/nav relative flex items-center">
        <NavLink
          to={item.to}
          className={({ isActive }) =>
            `flex-1 flex items-center gap-2.5 px-3 py-1.5 rounded-xl text-[13px] font-semibold transition-colors min-w-0 ${
              pinnable ? 'pr-8' : ''
            } ${
              isActive
                ? 'bg-indigo-50 text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-300'
                : 'text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800/70 hover:text-slate-900 dark:hover:text-slate-100'
            }`
          }
        >
          <IconComp className="w-4 h-4 shrink-0" />
          <span className="truncate">{item.label}</span>
        </NavLink>
        {pinnable && (
          <button
            type="button"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              togglePin(item.to);
            }}
            title={isPinned ? `Unpin ${item.label}` : `Pin ${item.label} to top`}
            aria-label={isPinned ? `Unpin ${item.label}` : `Pin ${item.label}`}
            className={`absolute right-1.5 p-1 rounded-lg transition-all ${
              isPinned
                ? 'text-indigo-600 dark:text-indigo-400 opacity-100 hover:bg-indigo-100/70 dark:hover:bg-indigo-500/20'
                : 'text-slate-400 opacity-0 group-hover/nav:opacity-100 focus:opacity-100 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-slate-700/60'
            }`}
          >
            <Pin className={`w-3 h-3 ${isPinned ? 'fill-current' : ''}`} />
          </button>
        )}
      </div>
    );
  };

  return (
    <div className="h-screen overflow-hidden flex bg-slate-50 dark:bg-slate-950 text-slate-900 dark:text-slate-100">
      {mobileOpen && (
        <div
          className="fixed inset-0 z-30 bg-slate-900/40 dark:bg-slate-950/75 backdrop-blur-xs lg:hidden"
          onClick={() => setMobileOpen(false)}
        />
      )}

      {/* Sidebar */}
      <aside
        className={`fixed inset-y-0 left-0 lg:static lg:h-full z-40 flex flex-col justify-between bg-white dark:bg-slate-900 border-r border-slate-200 dark:border-slate-800 transition-all duration-200 shrink-0 ${
          mobileOpen ? 'translate-x-0' : '-translate-x-full lg:translate-x-0'
        } ${collapsed ? 'w-[72px]' : 'w-[256px]'}`}
      >
        <div className="flex flex-col min-h-0 flex-1">
          <div className="h-16 px-4 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between gap-2 shrink-0">
            <button
              type="button"
              onClick={() => navigate('/dashboard/overview')}
              className="flex items-center gap-2.5 overflow-hidden text-left"
            >
              <div className="w-9 h-9 rounded-xl bg-indigo-600 text-white flex items-center justify-center shrink-0 shadow-xs">
                <GraduationCap className="w-5 h-5" />
              </div>
              {!collapsed && (
                <div className="min-w-0">
                  <div className="text-sm font-extrabold tracking-tight text-slate-900 dark:text-slate-100 leading-none truncate">
                    Smart Campus
                  </div>
                  <div className="text-[10px] font-bold uppercase tracking-widest text-indigo-600 dark:text-indigo-400 mt-1">
                    Admin Console
                  </div>
                </div>
              )}
            </button>
            <button
              type="button"
              onClick={() => setCollapsed((c) => !c)}
              className="hidden lg:inline-flex p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800"
              aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            >
              {collapsed ? <ChevronRight className="w-4 h-4" /> : <ChevronLeft className="w-4 h-4" />}
            </button>
          </div>

          <nav className="flex-1 overflow-y-auto p-3 space-y-3 scrollbar-thin">
            {/* Always-visible Overview */}
            {canAccess(OVERVIEW_ITEM.module) && (
              <div className="space-y-0.5">{renderNavItem(OVERVIEW_ITEM, { pinnable: false })}</div>
            )}

            {/* Pinned Favorites Section */}
            {pinnedItems.length > 0 && (
              <div className="pt-2 border-t border-slate-100 dark:border-slate-800/80 space-y-1">
                {!collapsed && (
                  <div className="px-3 flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider text-indigo-600 dark:text-indigo-400">
                    <Pin className="w-2.5 h-2.5 fill-current" />
                    Pinned
                  </div>
                )}
                <div className="space-y-0.5">
                  {pinnedItems.map((item) => renderNavItem(item, { pinnable: true }))}
                </div>
              </div>
            )}

            {/* Collapsible Accordion Groups */}
            {NAV_GROUPS.map((group) => {
              const visibleItems = group.items.filter((item) => canAccess(item.module));
              if (visibleItems.length === 0) return null;
              const isOpen = Boolean(openGroups[group.id]);
              const hasActiveChild = visibleItems.some(
                (item) => location.pathname === item.to || location.pathname.startsWith(`${item.to}/`)
              );

              if (collapsed) {
                return (
                  <div
                    key={group.id}
                    className="pt-2 border-t border-slate-100 dark:border-slate-800/80 space-y-0.5"
                  >
                    {visibleItems.map((item) => renderNavItem(item, { pinnable: false }))}
                  </div>
                );
              }

              return (
                <div
                  key={group.id}
                  className="pt-2 border-t border-slate-100 dark:border-slate-800/80 space-y-1"
                >
                  <button
                    type="button"
                    onClick={() => toggleGroup(group.id)}
                    aria-expanded={isOpen}
                    className={`w-full flex items-center justify-between px-3 py-1 rounded-lg text-[11px] font-bold uppercase tracking-wider transition-colors ${
                      hasActiveChild && !isOpen
                        ? 'text-indigo-600 dark:text-indigo-400 bg-indigo-50/60 dark:bg-indigo-500/10'
                        : 'text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/50'
                    }`}
                  >
                    <span className="truncate">{group.title}</span>
                    <span className="flex items-center gap-1 shrink-0">
                      <span className="text-[10px] font-mono opacity-75">{visibleItems.length}</span>
                      {isOpen ? (
                        <ChevronDown className="w-3.5 h-3.5" />
                      ) : (
                        <ChevronRight className="w-3.5 h-3.5" />
                      )}
                    </span>
                  </button>
                  {isOpen && (
                    <div className="space-y-0.5">
                      {visibleItems.map((item) => renderNavItem(item, { pinnable: true }))}
                    </div>
                  )}
                </div>
              );
            })}
          </nav>
        </div>

        {/* Compact Account Footer */}
        <div className="p-3 border-t border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/40 shrink-0">
          <div className={`flex items-center gap-2.5 ${collapsed ? 'flex-col' : 'justify-between'}`}>
            <div className={`flex items-center gap-2.5 min-w-0 ${collapsed ? 'justify-center' : ''}`}>
              <div className="w-8 h-8 rounded-full bg-indigo-600 text-white font-bold text-xs flex items-center justify-center shrink-0">
                {initials}
              </div>
              {!collapsed && (
                <div className="min-w-0">
                  <div className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">
                    {admin?.full_name}
                  </div>
                  <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500 truncate">
                    {(admin?.admin_type || '').replace(/_/g, ' ')}
                  </div>
                </div>
              )}
            </div>
            <button
              type="button"
              onClick={logout}
              title="Sign Out"
              aria-label="Sign Out"
              className="p-2 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-slate-500 dark:text-slate-400 hover:text-red-600 dark:hover:text-red-400 hover:border-red-200 dark:hover:border-red-900/50 transition-colors shrink-0"
            >
              <LogOut className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 flex flex-col min-w-0 h-full overflow-hidden">
        <header className="h-16 shrink-0 bg-white/90 dark:bg-slate-900/90 backdrop-blur-md border-b border-slate-200 dark:border-slate-800 px-4 sm:px-6 flex items-center justify-between gap-4 z-10">
          <div className="flex items-center gap-2.5 min-w-0">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              className="lg:hidden p-2 rounded-xl border border-slate-200 dark:border-slate-800 text-slate-600 dark:text-slate-300"
              aria-label="Open menu"
            >
              <Menu className="w-4 h-4" />
            </button>
            <div className="flex items-center gap-1.5 text-sm min-w-0">
              <span className="text-slate-400 font-medium hidden sm:inline">Console</span>
              {pathSegments.map((seg, i) => (
                <span key={`${seg}-${i}`} className="flex items-center gap-1.5 min-w-0">
                  <ChevronRight className="w-3.5 h-3.5 text-slate-400 shrink-0 hidden sm:inline" />
                  <span
                    className={`truncate capitalize ${
                      i === pathSegments.length - 1
                        ? 'font-bold text-slate-900 dark:text-slate-100'
                        : 'text-slate-500 dark:text-slate-400'
                    }`}
                  >
                    {seg.replace(/-/g, ' ')}
                  </span>
                </span>
              ))}
            </div>
          </div>

          <div className="flex items-center gap-2.5">
            <button
              type="button"
              onClick={() => setCmdOpen(true)}
              className="flex items-center gap-2.5 px-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-xs text-slate-500 dark:text-slate-400 hover:border-indigo-400 dark:hover:border-indigo-500 transition-colors"
            >
              <Search className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">Quick search...</span>
              <kbd className="hidden md:inline-block px-1.5 py-0.5 text-[10px] font-mono font-bold rounded bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-slate-500">
                Ctrl K
              </kbd>
            </button>

            <button
              type="button"
              onClick={toggleTheme}
              title={theme === 'light' ? 'Switch to Dark Mode' : 'Switch to Light Mode'}
              aria-label={theme === 'light' ? 'Switch to Dark Mode' : 'Switch to Light Mode'}
              className="p-2 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-slate-600 dark:text-slate-300 hover:border-indigo-400 dark:hover:border-indigo-500 hover:text-indigo-600 dark:hover:text-indigo-400 transition-colors"
            >
              {theme === 'light' ? <Moon className="w-4 h-4" /> : <Sun className="w-4 h-4" />}
            </button>
          </div>
        </header>

        <main
          className={`flex-1 overflow-y-auto scrollbar-thin ${
            isMapFullBleed ? 'p-0' : 'p-5 sm:p-7'
          }`}
        >
          <div className={isMapFullBleed ? 'h-full w-full' : 'max-w-[1440px] mx-auto'}>
            <ErrorBoundary resetKey={location.pathname}>
              <Outlet />
            </ErrorBoundary>
          </div>
        </main>
      </div>

      <CommandPalette open={cmdOpen} onClose={() => setCmdOpen(false)} />
    </div>
  );
}
