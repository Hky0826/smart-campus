import { useMemo, useState } from 'react';
import { Check, ChevronDown, ChevronUp, Layers, Plus, Search, Sparkles, X } from 'lucide-react';

/**
 * Derive a clean category label from an Access Group name (e.g. "Faculty: FCE" -> "Faculty").
 * Groups without a "Prefix: ..." pattern fall under "General".
 */
export function getAccessGroupCategory(group) {
  const name = String(group?.group_name || '').trim();
  const idx = name.indexOf(':');
  if (idx > 0 && idx <= 20) {
    return name.slice(0, idx).trim();
  }
  return 'General';
}

/**
 * Strip the category prefix when displaying inside a category-filtered view,
 * or keep the full name when viewing "All".
 */
function formatGroupDisplayName(group, activeCategory) {
  const name = String(group?.group_name || '').trim();
  if (activeCategory && activeCategory !== 'ALL' && activeCategory !== 'SELECTED' && activeCategory !== 'General') {
    const prefix = `${activeCategory}:`;
    if (name.startsWith(prefix)) {
      return name.slice(prefix.length).trim() || name;
    }
  }
  return name;
}

/**
 * Normalize metadata across both `/api/iam/access-groups` and `/api/infra/rbac-matrix` shapes.
 */
export function getAccessGroupMeta(group) {
  const roleNames = Array.isArray(group?.role_names)
    ? group.role_names
    : Array.isArray(group?.roles)
      ? group.roles.map((r) => r.role_name).filter(Boolean)
      : [];
  const roleCount = Array.isArray(group?.role_ids) ? group.role_ids.length : roleNames.length;
  const staticUserCount =
    typeof group?.user_count === 'number'
      ? group.user_count
      : Array.isArray(group?.users)
        ? group.users.length
        : 0;
  const dynamicUserCount = typeof group?.dynamic_user_count === 'number' ? group.dynamic_user_count : 0;
  const effectiveUserCount =
    typeof group?.effective_user_count === 'number' ? group.effective_user_count : null;
  const ruleSummaries = Array.isArray(group?.rule_summaries) ? group.rule_summaries : [];
  const isDynamic = ruleSummaries.length > 0 || dynamicUserCount > 0;

  const parts = [];
  if (roleNames.length > 0) {
    parts.push(roleNames.join(', '));
  } else if (roleCount > 0) {
    parts.push(`${roleCount} role${roleCount === 1 ? '' : 's'}`);
  }
  if (dynamicUserCount > 0) {
    parts.push(`${dynamicUserCount.toLocaleString()} matched`);
  } else if (effectiveUserCount !== null && effectiveUserCount > 0 && roleCount === 0 && staticUserCount === 0) {
    parts.push(`${effectiveUserCount.toLocaleString()} users`);
  }
  if (staticUserCount > 0) {
    parts.push(`+${staticUserCount} direct`);
  }
  if (parts.length === 0) {
    parts.push(isDynamic ? 'Dynamic rule · 0 matched' : 'Empty group');
  }

  return {
    roleNames,
    roleCount,
    staticUserCount,
    dynamicUserCount,
    ruleSummaries,
    isDynamic,
    summaryLine: parts.join(' · '),
  };
}

/**
 * Compute sorted category tabs with counts for a list of access groups.
 */
export function buildGroupCategories(groups) {
  const counts = new Map();
  for (const g of groups || []) {
    const cat = getAccessGroupCategory(g);
    counts.set(cat, (counts.get(cat) || 0) + 1);
  }
  const preferredOrder = ['General', 'Faculty', 'Dept', 'Programme', 'Course'];
  const sorted = Array.from(counts.entries()).sort((a, b) => {
    const ia = preferredOrder.indexOf(a[0]);
    const ib = preferredOrder.indexOf(b[0]);
    if (ia !== -1 && ib !== -1) return ia - ib;
    if (ia !== -1) return -1;
    if (ib !== -1) return 1;
    return a[0].localeCompare(b[0]);
  });
  return sorted.map(([name, count]) => ({ name, count }));
}

/**
 * Reusable, scalable Access Group picker designed for 100+ groups.
 *
 * Features:
 * - Pinned assigned & inherited group chips at the top with 1-click remove
 * - Instant search across group name, description, roles, and dynamic rule summaries
 * - Automatic category filter pills (All, Selected, General, Faculty, Dept, Programme, ...)
 * - Bounded scroll viewport so surrounding sections (Individual Roles / Users) stay accessible
 * - Optional collapsible picker mode (`collapsible`) for compact sidebars (Map Inspector / Device Detail)
 */
export function AccessGroupPicker({
  groups = [],
  assignedIds = [],
  inheritedIds = [],
  onToggle,
  disabled = false,
  busyGroupId = null,
  collapsible = false,
  defaultExpanded = true,
  maxListHeightClass = 'max-h-60',
  compact = false,
  emptyLabel = 'No access groups assigned.',
  onManageGroups,
  autoFocusSearch = false,
  hideAssignedChips = false,
}) {
  const [search, setSearch] = useState('');
  const [category, setCategory] = useState('ALL');
  const [expanded, setExpanded] = useState(!collapsible || defaultExpanded);

  const assignedSet = useMemo(() => new Set(assignedIds || []), [assignedIds]);
  const inheritedSet = useMemo(() => new Set(inheritedIds || []), [inheritedIds]);

  const groupsById = useMemo(
    () => new Map((groups || []).map((g) => [g.group_id, g])),
    [groups]
  );

  const assignedGroups = useMemo(
    () => (assignedIds || []).map((id) => groupsById.get(id)).filter(Boolean),
    [assignedIds, groupsById]
  );

  const inheritedGroups = useMemo(
    () =>
      (inheritedIds || [])
        .filter((id) => !assignedSet.has(id))
        .map((id) => groupsById.get(id))
        .filter(Boolean),
    [inheritedIds, assignedSet, groupsById]
  );

  const categories = useMemo(() => buildGroupCategories(groups), [groups]);

  const filteredGroups = useMemo(() => {
    const q = search.trim().toLowerCase();
    return (groups || [])
      .filter((g) => {
        if (category === 'SELECTED') {
          if (!assignedSet.has(g.group_id) && !inheritedSet.has(g.group_id)) return false;
        } else if (category !== 'ALL') {
          if (getAccessGroupCategory(g) !== category) return false;
        }
        if (!q) return true;
        const meta = getAccessGroupMeta(g);
        const haystack = [
          g.group_name,
          g.description,
          ...meta.roleNames,
          ...meta.ruleSummaries,
        ]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        return haystack.includes(q);
      })
      .sort((a, b) => {
        // Float directly assigned groups first, then inherited, then alphabetical
        const aAssigned = assignedSet.has(a.group_id) ? 0 : inheritedSet.has(a.group_id) ? 1 : 2;
        const bAssigned = assignedSet.has(b.group_id) ? 0 : inheritedSet.has(b.group_id) ? 1 : 2;
        if (aAssigned !== bAssigned) return aAssigned - bAssigned;
        return String(a.group_name || '').localeCompare(String(b.group_name || ''));
      });
  }, [groups, search, category, assignedSet, inheritedSet]);

  if (groups.length === 0) {
    return (
      <div className="rounded-xl border border-dashed border-slate-200 dark:border-slate-800 p-3 text-center space-y-2">
        <p className="text-xs text-slate-400">No access groups created yet.</p>
        {onManageGroups && (
          <button
            type="button"
            onClick={onManageGroups}
            className="text-xs font-bold text-indigo-600 dark:text-indigo-400 hover:underline"
          >
            + Create Access Group
          </button>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-2.5">
      {/* Pinned Assigned & Inherited Chips */}
      {!hideAssignedChips && (
        <div className="flex flex-wrap items-center gap-1.5">
          {assignedGroups.map((g) => (
            <span
              key={g.group_id}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 border border-indigo-200/80 dark:border-indigo-500/30 max-w-full"
            >
              <Layers className="w-3 h-3 shrink-0 opacity-75" />
              <span className="truncate max-w-[200px]" title={g.group_name}>
                {g.group_name}
              </span>
              <button
                type="button"
                disabled={disabled || busyGroupId === g.group_id}
                onClick={() => onToggle(g.group_id, true)}
                className="hover:text-red-600 dark:hover:text-red-400 ml-0.5 shrink-0 disabled:opacity-40"
                aria-label={`Remove ${g.group_name}`}
              >
                <X className="w-3 h-3" />
              </button>
            </span>
          ))}

          {inheritedGroups.map((g) => (
            <span
              key={`inh-${g.group_id}`}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-emerald-50 dark:bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border border-emerald-200/70 dark:border-emerald-500/20 max-w-full"
              title={`Inherited from parent node: ${g.group_name}`}
            >
              <span className="truncate max-w-[180px]">{g.group_name}</span>
              <span className="text-[9px] opacity-75 shrink-0">(node)</span>
            </span>
          ))}

          {assignedGroups.length === 0 && inheritedGroups.length === 0 && (
            <span className="text-xs text-slate-400">{emptyLabel}</span>
          )}
        </div>
      )}

      {/* Collapsible Toggle Bar */}
      {collapsible && (
        <button
          type="button"
          onClick={() => setExpanded((prev) => !prev)}
          className="w-full flex items-center justify-between px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-950/70 hover:border-indigo-400 dark:hover:border-indigo-500/50 text-xs font-bold text-slate-700 dark:text-slate-200 transition-colors"
        >
          <span className="flex items-center gap-1.5">
            <Plus className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400" />
            {expanded ? 'Hide Group Picker' : `Assign / Edit Groups (${groups.length} available)`}
          </span>
          {expanded ? (
            <ChevronUp className="w-3.5 h-3.5 text-slate-400" />
          ) : (
            <ChevronDown className="w-3.5 h-3.5 text-slate-400" />
          )}
        </button>
      )}

      {/* Searchable + Categorized Bounded Picker */}
      {expanded && (
        <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/50 dark:bg-slate-950/50 overflow-hidden">
          {/* Search Input */}
          <div className="p-2 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/90 space-y-2">
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
              <input
                type="text"
                autoFocus={autoFocusSearch}
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={`Search ${groups.length} groups, faculties, programmes...`}
                className="w-full pl-8 pr-7 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 text-xs text-slate-900 dark:text-slate-100 placeholder:text-slate-400 focus:outline-none focus:border-indigo-500 focus:bg-white dark:focus:bg-slate-950"
              />
              {search && (
                <button
                  type="button"
                  onClick={() => setSearch('')}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600 dark:hover:text-slate-200"
                  aria-label="Clear search"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>

            {/* Category Pills */}
            {categories.length > 1 && (
              <div className="flex flex-wrap items-center gap-1">
                <button
                  type="button"
                  onClick={() => setCategory('ALL')}
                  className={`px-2 py-0.5 rounded-md text-[10px] font-bold transition-colors ${
                    category === 'ALL'
                      ? 'bg-indigo-600 text-white'
                      : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700'
                  }`}
                >
                  All ({groups.length})
                </button>
                {(assignedGroups.length > 0 || inheritedGroups.length > 0) && (
                  <button
                    type="button"
                    onClick={() => setCategory('SELECTED')}
                    className={`px-2 py-0.5 rounded-md text-[10px] font-bold transition-colors ${
                      category === 'SELECTED'
                        ? 'bg-indigo-600 text-white'
                        : 'bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-500/25'
                    }`}
                  >
                    Active ({assignedGroups.length + inheritedGroups.length})
                  </button>
                )}
                {categories.map((cat) => (
                  <button
                    key={cat.name}
                    type="button"
                    onClick={() => setCategory(cat.name)}
                    className={`px-2 py-0.5 rounded-md text-[10px] font-bold transition-colors ${
                      category === cat.name
                        ? 'bg-indigo-600 text-white'
                        : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700'
                    }`}
                  >
                    {cat.name} ({cat.count})
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* Bounded Scrollable Group List */}
          <div className={`${maxListHeightClass} overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800/80 scrollbar-thin`}>
            {filteredGroups.length === 0 ? (
              <div className="p-4 text-center text-xs text-slate-400">
                No access groups match &ldquo;{search || category}&rdquo;.
              </div>
            ) : (
              filteredGroups.map((g) => {
                const assigned = assignedSet.has(g.group_id);
                const inherited = !assigned && inheritedSet.has(g.group_id);
                const meta = getAccessGroupMeta(g);
                const isBusy = disabled || busyGroupId === g.group_id;
                const displayName = formatGroupDisplayName(g, category);

                return (
                  <button
                    key={g.group_id}
                    type="button"
                    disabled={isBusy}
                    onClick={() => onToggle(g.group_id, assigned)}
                    className={`w-full text-left flex items-start justify-between gap-2.5 transition-colors disabled:opacity-50 ${
                      compact ? 'px-2.5 py-2' : 'px-3 py-2.5'
                    } ${
                      assigned
                        ? 'bg-indigo-50/70 dark:bg-indigo-500/10 hover:bg-indigo-50 dark:hover:bg-indigo-500/15'
                        : 'bg-white/80 dark:bg-slate-900/40 hover:bg-slate-50 dark:hover:bg-slate-800/60'
                    }`}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5 min-w-0">
                        <span
                          className={`${compact ? 'text-xs' : 'text-[13px]'} font-bold truncate ${
                            assigned
                              ? 'text-indigo-900 dark:text-indigo-200'
                              : 'text-slate-800 dark:text-slate-100'
                          }`}
                          title={g.group_name}
                        >
                          {displayName}
                        </span>
                        {meta.isDynamic && (
                          <Sparkles
                            className="w-3 h-3 text-violet-500 shrink-0"
                            title="Dynamic rule-based group"
                          />
                        )}
                      </div>
                      <div className="text-[10px] text-slate-500 dark:text-slate-400 mt-0.5 truncate">
                        {meta.summaryLine}
                        {inherited && (
                          <span className="text-emerald-600 dark:text-emerald-400 font-semibold">
                            {' '}· Inherited from node
                          </span>
                        )}
                      </div>
                      {!compact && meta.ruleSummaries.length > 0 && (
                        <div className="flex flex-wrap gap-1 mt-1">
                          {meta.ruleSummaries.slice(0, 2).map((rs, idx) => (
                            <span
                              key={idx}
                              className="inline-flex items-center px-1.5 py-0.5 rounded bg-violet-50 dark:bg-violet-500/15 text-[10px] font-semibold text-violet-700 dark:text-violet-300"
                            >
                              {rs}
                            </span>
                          ))}
                          {meta.ruleSummaries.length > 2 && (
                            <span className="text-[10px] text-slate-400 self-center">
                              +{meta.ruleSummaries.length - 2} more
                            </span>
                          )}
                        </div>
                      )}
                    </div>

                    <div
                      className={`mt-0.5 w-4 h-4 rounded flex items-center justify-center shrink-0 border transition-colors ${
                        assigned
                          ? 'bg-indigo-600 border-indigo-600 text-white'
                          : inherited
                            ? 'bg-emerald-50 dark:bg-emerald-500/20 border-emerald-400 text-emerald-600 dark:text-emerald-300'
                            : 'border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950'
                      }`}
                    >
                      {(assigned || inherited) && <Check className="w-3 h-3 stroke-[3]" />}
                    </div>
                  </button>
                );
              })
            )}
          </div>

          {/* Footer status bar */}
          <div className="px-2.5 py-1.5 border-t border-slate-200 dark:border-slate-800 bg-white/90 dark:bg-slate-900/90 flex items-center justify-between text-[10px] text-slate-400">
            <span>
              Showing {filteredGroups.length} of {groups.length} groups
            </span>
            {onManageGroups && (
              <button
                type="button"
                onClick={onManageGroups}
                className="font-semibold text-indigo-600 dark:text-indigo-400 hover:underline"
              >
                Manage Groups →
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
