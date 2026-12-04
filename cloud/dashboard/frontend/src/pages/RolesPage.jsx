import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Edit3,
  Info,
  Layers,
  Lock,
  Plus,
  Search,
  Shield,
  Sparkles,
  Trash2,
  UserCheck,
  UserPlus,
  X,
} from 'lucide-react';
import { cloudApi } from '../lib/cloudApi';
import { useToast } from '../providers/ToastProvider';
import { DataTable } from '../components/ui/DataTable';
import { StatusBadge } from '../components/ui/StatusBadge';
import { ConfirmDialog } from '../components/ui/ConfirmDialog';
import {
  buildGroupCategories,
  getAccessGroupCategory,
  getAccessGroupMeta,
} from '../components/AccessGroupPicker';

const STUDY_LEVELS = ['FOUNDATION', 'DIPLOMA', 'DEGREE', 'MASTER', 'PHD', 'OTHER'];
const STAFF_TYPES = ['ADMINISTRATIVE', 'TECHNICAL', 'SECURITY', 'FACILITIES', 'OTHER'];

function emptyRule() {
  return {
    role_name: '',
    faculty_id: '',
    programme_id: '',
    study_level: '',
    intake: '',
    course_id: '',
    semester: '',
    department_id: '',
    staff_type: '',
    position_contains: '',
  };
}

function serializeRuleForApi(r) {
  const out = {};
  if (r.role_name) out.role_name = r.role_name;
  if (r.faculty_id) out.faculty_id = r.faculty_id;
  if (r.programme_id) out.programme_id = r.programme_id;
  if (r.study_level) out.study_level = r.study_level;
  if (r.intake && /^\d{6}$/.test(String(r.intake).trim())) out.intake = parseInt(String(r.intake).trim(), 10);
  if (r.course_id) out.course_id = parseInt(String(r.course_id), 10);
  if (r.course_id && r.semester && /^\d{6}$/.test(String(r.semester).trim())) {
    out.semester = parseInt(String(r.semester).trim(), 10);
  }
  if (r.department_id) out.department_id = r.department_id;
  if (r.staff_type) out.staff_type = r.staff_type;
  if (r.position_contains && r.position_contains.trim()) out.position_contains = r.position_contains.trim();
  return out;
}

function hydrateRuleFromApi(r) {
  return {
    role_name: r?.role_name || '',
    faculty_id: r?.faculty_id || '',
    programme_id: r?.programme_id || '',
    study_level: r?.study_level || '',
    intake: r?.intake != null ? String(r.intake) : '',
    course_id: r?.course_id != null ? String(r.course_id) : '',
    semester: r?.semester != null ? String(r.semester) : '',
    department_id: r?.department_id || '',
    staff_type: r?.staff_type || '',
    position_contains: r?.position_contains || '',
  };
}

export function RolesPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialTab = searchParams.get('tab') === 'groups' ? 'groups' : 'roles';
  const [activeTab, setActiveTab] = useState(initialTab);

  const queryClient = useQueryClient();
  const toast = useToast();

  // Role edit modal state (system roles are fixed; description-only edit)
  const [roleModal, setRoleModal] = useState({ open: false, role: null });
  const [roleName, setRoleName] = useState('');
  const [roleDescription, setRoleDescription] = useState('');
  const [savingRole, setSavingRole] = useState(false);
  const [deleteRoleTarget, setDeleteRoleTarget] = useState(null);

  // Access Group modal state
  const [groupModal, setGroupModal] = useState({ open: false, group: null });
  const [groupName, setGroupName] = useState('');
  const [groupDescription, setGroupDescription] = useState('');
  const [selectedRoleIds, setSelectedRoleIds] = useState([]);
  const [selectedUsers, setSelectedUsers] = useState([]);
  const [membershipRules, setMembershipRules] = useState([]);
  const [userQuery, setUserQuery] = useState('');
  const [savingGroup, setSavingGroup] = useState(false);
  const [deleteGroupTarget, setDeleteGroupTarget] = useState(null);

  // Access Group list filters
  const [groupSearch, setGroupSearch] = useState('');
  const [groupCategory, setGroupCategory] = useState('ALL');

  // Live rule preview state
  const [previewData, setPreviewData] = useState(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState('');
  const [showSampleUsers, setShowSampleUsers] = useState(false);

  const { data: roles = [], isLoading: loadingRoles } = useQuery({
    queryKey: ['roles'],
    queryFn: () => cloudApi.get('/api/iam/roles'),
  });

  const { data: groups = [], isLoading: loadingGroups } = useQuery({
    queryKey: ['access-groups'],
    queryFn: () => cloudApi.get('/api/iam/access-groups'),
  });

  const { data: ruleRefs } = useQuery({
    queryKey: ['access-group-rule-refs'],
    queryFn: async () => {
      const [faculties, programmes, departments, courses] = await Promise.all([
        cloudApi.get('/api/refs/faculties'),
        cloudApi.get('/api/refs/programmes'),
        cloudApi.get('/api/refs/departments'),
        cloudApi.get('/api/academics/courses'),
      ]);
      return { faculties, programmes, departments, courses };
    },
    staleTime: 60_000,
  });

  const { data: userSearchRes } = useQuery({
    queryKey: ['user-picker', userQuery],
    queryFn: () =>
      cloudApi.get(`/api/iam/users/paginated?page=1&page_size=15&q=${encodeURIComponent(userQuery.trim())}`),
    enabled: groupModal.open,
    staleTime: 15_000,
  });

  const userCandidates = useMemo(() => {
    const items = userSearchRes?.items || [];
    const chosenIds = new Set(selectedUsers.map((u) => u.user_id));
    return items.filter((u) => !chosenIds.has(u.user_id));
  }, [userSearchRes, selectedUsers]);

  // Debounced live preview of matched active users in Access Group modal
  useEffect(() => {
    if (!groupModal.open) return;
    const validRules = membershipRules.map(serializeRuleForApi).filter((r) => Object.keys(r).length > 0);
    const hasAnything = selectedRoleIds.length > 0 || selectedUsers.length > 0 || validRules.length > 0;
    if (!hasAnything) {
      setPreviewData({
        total_matched: 0,
        role_matched_count: 0,
        dynamic_matched_count: 0,
        static_user_count: 0,
        rule_summaries: [],
        sample_users: [],
      });
      setPreviewError('');
      return;
    }

    let cancelled = false;
    const timer = setTimeout(async () => {
      setPreviewLoading(true);
      setPreviewError('');
      try {
        const res = await cloudApi.post('/api/iam/access-groups/preview-rules', {
          role_ids: selectedRoleIds,
          user_ids: selectedUsers.map((u) => u.user_id),
          membership_rules: validRules,
        });
        if (!cancelled) setPreviewData(res);
      } catch (err) {
        if (!cancelled) setPreviewError(err.message || 'Unable to preview rules');
      } finally {
        if (!cancelled) setPreviewLoading(false);
      }
    }, 250);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [groupModal.open, selectedRoleIds, selectedUsers, membershipRules]);

  const switchTab = (tab) => {
    setActiveTab(tab);
    setSearchParams(tab === 'groups' ? { tab: 'groups' } : {}, { replace: true });
  };

  // --- Role Handlers ---
  const openRoleModal = (role) => {
    setRoleName(role?.role_name || '');
    setRoleDescription(role?.description || '');
    setRoleModal({ open: true, role });
  };

  const handleSaveRole = async (e) => {
    e.preventDefault();
    if (!roleModal.role) return;
    setSavingRole(true);
    try {
      const payload = roleModal.role.is_system
        ? { description: roleDescription }
        : { role_name: roleName.trim(), description: roleDescription };
      await cloudApi.put(`/api/iam/roles/${roleModal.role.role_id}`, payload);
      toast.success('Role updated.');
      queryClient.invalidateQueries({ queryKey: ['roles'] });
      queryClient.invalidateQueries({ queryKey: ['rbac-matrix'] });
      setRoleModal({ open: false, role: null });
    } catch (err) {
      toast.error(err.message);
    } finally {
      setSavingRole(false);
    }
  };

  const handleDeleteRole = async () => {
    if (!deleteRoleTarget) return;
    try {
      await cloudApi.delete(`/api/iam/roles/${deleteRoleTarget.role_id}`);
      toast.success('Role deleted.');
      queryClient.invalidateQueries({ queryKey: ['roles'] });
      queryClient.invalidateQueries({ queryKey: ['rbac-matrix'] });
    } catch (err) {
      toast.error(err.message);
    } finally {
      setDeleteRoleTarget(null);
    }
  };

  // --- Access Group Handlers ---
  const openGroupModal = (group = null) => {
    setGroupName(group?.group_name || '');
    setGroupDescription(group?.description || '');
    setSelectedRoleIds((group?.roles || []).map((r) => r.role_id));
    setSelectedUsers(group?.users || []);
    setMembershipRules((group?.membership_rules || []).map(hydrateRuleFromApi));
    setUserQuery('');
    setShowSampleUsers(false);
    setPreviewData(null);
    setPreviewError('');
    setGroupModal({ open: true, group });
  };

  const toggleGroupRole = (roleId) => {
    setSelectedRoleIds((prev) =>
      prev.includes(roleId) ? prev.filter((id) => id !== roleId) : [...prev, roleId]
    );
  };

  const addUserToGroup = (user) => {
    setSelectedUsers((prev) => [
      ...prev,
      { user_id: user.user_id, full_name: user.full_name, email: user.email, is_active: user.is_active },
    ]);
  };

  const removeUserFromGroup = (userId) => {
    setSelectedUsers((prev) => prev.filter((u) => u.user_id !== userId));
  };

  const addRuleRow = () => {
    setMembershipRules((prev) => [...prev, emptyRule()]);
  };

  const updateRuleField = (idx, patch) => {
    setMembershipRules((prev) =>
      prev.map((rule, i) => {
        if (i !== idx) return rule;
        const next = { ...rule, ...patch };
        if ('faculty_id' in patch && patch.faculty_id && next.programme_id) {
          const prog = (ruleRefs?.programmes || []).find((p) => p.programme_id === next.programme_id);
          if (prog && prog.faculty_id !== patch.faculty_id) {
            next.programme_id = '';
          }
        }
        if ('course_id' in patch && !patch.course_id) {
          next.semester = '';
        }
        return next;
      })
    );
  };

  const removeRuleRow = (idx) => {
    setMembershipRules((prev) => prev.filter((_, i) => i !== idx));
  };

  const handleSaveGroup = async (e) => {
    e.preventDefault();
    const serializedRules = membershipRules.map(serializeRuleForApi);
    if (serializedRules.some((r) => Object.keys(r).length === 0)) {
      toast.error('Each dynamic rule must specify at least one condition (or remove empty rule cards).');
      return;
    }
    setSavingGroup(true);
    try {
      const payload = {
        group_name: groupName.trim(),
        description: groupDescription.trim() || null,
        role_ids: selectedRoleIds,
        user_ids: selectedUsers.map((u) => u.user_id),
        membership_rules: serializedRules,
      };
      if (groupModal.group) {
        await cloudApi.put(`/api/iam/access-groups/${groupModal.group.group_id}`, payload);
        toast.success('Access group updated.');
      } else {
        await cloudApi.post('/api/iam/access-groups', payload);
        toast.success('Access group created.');
      }
      queryClient.invalidateQueries({ queryKey: ['access-groups'] });
      queryClient.invalidateQueries({ queryKey: ['rbac-matrix'] });
      setGroupModal({ open: false, group: null });
    } catch (err) {
      toast.error(err.message);
    } finally {
      setSavingGroup(false);
    }
  };

  const handleDeleteGroup = async () => {
    if (!deleteGroupTarget) return;
    try {
      await cloudApi.delete(`/api/iam/access-groups/${deleteGroupTarget.group_id}`);
      toast.success('Access group deleted.');
      queryClient.invalidateQueries({ queryKey: ['access-groups'] });
      queryClient.invalidateQueries({ queryKey: ['rbac-matrix'] });
    } catch (err) {
      toast.error(err.message);
    } finally {
      setDeleteGroupTarget(null);
    }
  };

  const roleColumns = useMemo(
    () => [
      {
        id: 'id',
        header: 'ID',
        cell: ({ row }) => <span className="font-mono text-xs text-slate-500">#{row.original.role_id}</span>,
      },
      {
        id: 'name',
        header: 'Role Name',
        cell: ({ row }) => (
          <div className="flex items-center gap-2">
            <StatusBadge variant="info">{row.original.role_name}</StatusBadge>
            {row.original.is_system && (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-slate-700">
                <Lock className="w-2.5 h-2.5" /> System
              </span>
            )}
          </div>
        ),
      },
      {
        id: 'desc',
        header: 'Description',
        cell: ({ row }) => <span className="text-sm text-slate-600 dark:text-slate-400">{row.original.description || '—'}</span>,
      },
      {
        id: 'actions',
        header: 'Actions',
        meta: { align: 'right' },
        cell: ({ row }) => (
          <div className="flex justify-end gap-1">
            <button
              type="button"
              onClick={() => openRoleModal(row.original)}
              title="Edit role description"
              className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              <Edit3 className="w-4 h-4" />
            </button>
            {!row.original.is_system && (
              <button
                type="button"
                onClick={() => setDeleteRoleTarget(row.original)}
                title="Delete legacy custom role"
                className="p-1.5 rounded-lg text-slate-500 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-500/15"
              >
                <Trash2 className="w-4 h-4" />
              </button>
            )}
          </div>
        ),
      },
    ],
    []
  );

  const groupColumns = useMemo(
    () => [
      {
        id: 'group_name',
        header: 'Access Group',
        cell: ({ row }) => (
          <div>
            <div className="font-bold text-slate-900 dark:text-slate-100">{row.original.group_name}</div>
            {row.original.description && (
              <div className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">{row.original.description}</div>
            )}
          </div>
        ),
      },
      {
        id: 'roles',
        header: 'Roles & Dynamic Rules',
        cell: ({ row }) => {
          const rList = row.original.roles || [];
          const summaries = row.original.rule_summaries || [];
          if (rList.length === 0 && summaries.length === 0) {
            return <span className="text-xs text-slate-400">Direct users only</span>;
          }
          return (
            <div className="flex flex-wrap gap-1">
              {rList.map((r) => (
                <StatusBadge key={r.role_id} variant="info">
                  {r.role_name}
                </StatusBadge>
              ))}
              {summaries.map((s, idx) => (
                <span
                  key={idx}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-violet-50 dark:bg-violet-500/15 text-violet-700 dark:text-violet-300 border border-violet-200 dark:border-violet-500/30"
                >
                  <Sparkles className="w-2.5 h-2.5 shrink-0" /> {s}
                </span>
              ))}
            </div>
          );
        },
      },
      {
        id: 'users',
        header: 'Matched Users',
        cell: ({ row }) => {
          const uList = row.original.users || [];
          const dynCount = row.original.dynamic_user_count || 0;
          const effCount = row.original.effective_user_count || 0;
          return (
            <div className="space-y-1">
              <div className="text-xs font-semibold text-slate-700 dark:text-slate-200">
                {effCount} active user{effCount === 1 ? '' : 's'}
                {dynCount > 0 && (
                  <span className="ml-1.5 text-[11px] font-normal text-violet-600 dark:text-violet-400">
                    ({dynCount} via rules)
                  </span>
                )}
              </div>
              {uList.length > 0 && (
                <div className="flex flex-wrap items-center gap-1">
                  {uList.slice(0, 2).map((u) => (
                    <span
                      key={u.user_id}
                      className="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                    >
                      +{u.full_name}
                    </span>
                  ))}
                  {uList.length > 2 && (
                    <span className="text-[10px] font-semibold text-slate-500">+{uList.length - 2} override(s)</span>
                  )}
                </div>
              )}
            </div>
          );
        },
      },
      {
        id: 'usage',
        header: 'Assigned To',
        cell: ({ row }) => (
          <span className="text-xs font-mono text-slate-500">
            {row.original.node_count} room{row.original.node_count === 1 ? '' : 's'} · {row.original.device_count} device{row.original.device_count === 1 ? '' : 's'}
          </span>
        ),
      },
      {
        id: 'actions',
        header: 'Actions',
        meta: { align: 'right' },
        cell: ({ row }) => (
          <div className="flex justify-end gap-1">
            <button
              type="button"
              onClick={() => openGroupModal(row.original)}
              className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              <Edit3 className="w-4 h-4" />
            </button>
            <button
              type="button"
              onClick={() => setDeleteGroupTarget(row.original)}
              className="p-1.5 rounded-lg text-slate-500 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-500/15"
            >
              <Trash2 className="w-4 h-4" />
            </button>
          </div>
        ),
      },
    ],
    []
  );

  const groupCategories = useMemo(() => buildGroupCategories(groups), [groups]);

  const filteredGroups = useMemo(() => {
    const q = groupSearch.trim().toLowerCase();
    return groups.filter((g) => {
      if (groupCategory !== 'ALL' && getAccessGroupCategory(g) !== groupCategory) {
        return false;
      }
      if (!q) return true;
      const meta = getAccessGroupMeta(g);
      const hay = [g.group_name, g.description, ...meta.roleNames, ...meta.ruleSummaries]
        .filter(Boolean)
        .join(' ')
        .toLowerCase();
      return hay.includes(q);
    });
  }, [groups, groupSearch, groupCategory]);

  return (
    <div className="space-y-5">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-extrabold text-slate-900 dark:text-slate-100 tracking-tight">
            Access Roles & Groups
          </h1>
          <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
            Core institutional affiliations are fixed. Use Access Groups with dynamic attribute rules for faculty, programme, study level, intake, course, or department access.
          </p>
        </div>

        <div className="flex items-center gap-3">
          <div className="inline-flex rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-1">
            <button
              type="button"
              onClick={() => switchTab('roles')}
              className={`px-3.5 py-1.5 rounded-lg text-xs font-bold flex items-center gap-1.5 transition-colors ${
                activeTab === 'roles'
                  ? 'bg-indigo-600 text-white'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900'
              }`}
            >
              <Shield className="w-3.5 h-3.5" /> System Roles ({roles.length})
            </button>
            <button
              type="button"
              onClick={() => switchTab('groups')}
              className={`px-3.5 py-1.5 rounded-lg text-xs font-bold flex items-center gap-1.5 transition-colors ${
                activeTab === 'groups'
                  ? 'bg-indigo-600 text-white'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900'
              }`}
            >
              <Layers className="w-3.5 h-3.5" /> Access Groups ({groups.length})
            </button>
          </div>

          {activeTab === 'groups' && (
            <button
              type="button"
              onClick={() => openGroupModal(null)}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white"
            >
              <Plus className="w-4 h-4" /> Create Group
            </button>
          )}
        </div>
      </div>

      {activeTab === 'roles' && (
        <div className="flex items-start justify-between gap-3 p-3.5 rounded-2xl border border-indigo-200 dark:border-indigo-500/30 bg-indigo-50/70 dark:bg-indigo-500/10 text-xs text-indigo-900 dark:text-indigo-200">
          <div className="flex items-start gap-2.5">
            <Info className="w-4 h-4 text-indigo-600 dark:text-indigo-400 shrink-0 mt-0.5" />
            <div>
              <strong>Protected Core Affiliations:</strong> The 5 institutional roles (<code>ADMIN</code>, <code>STAFF</code>, <code>LECTURER</code>, <code>STUDENT</code>, <code>VISITOR</code>) are locked to preserve profile schemas, RAG policies, and campus navigation. To grant access by department, faculty, programme, study level, intake, or course, create a dynamic{' '}
              <button
                type="button"
                onClick={() => switchTab('groups')}
                className="font-bold underline hover:text-indigo-700 dark:hover:text-indigo-100"
              >
                Access Group
              </button>
              .
            </div>
          </div>
        </div>
      )}

      {activeTab === 'roles' ? (
        <DataTable columns={roleColumns} data={roles} loading={loadingRoles} total={roles.length} />
      ) : (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-3">
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                onClick={() => setGroupCategory('ALL')}
                className={`px-2.5 py-1 rounded-lg text-xs font-bold transition-colors ${
                  groupCategory === 'ALL'
                    ? 'bg-indigo-600 text-white'
                    : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700'
                }`}
              >
                All ({groups.length})
              </button>
              {groupCategories.map((cat) => (
                <button
                  key={cat.name}
                  type="button"
                  onClick={() => setGroupCategory(cat.name)}
                  className={`px-2.5 py-1 rounded-lg text-xs font-bold transition-colors ${
                    groupCategory === cat.name
                      ? 'bg-indigo-600 text-white'
                      : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700'
                  }`}
                >
                  {cat.name} ({cat.count})
                </button>
              ))}
            </div>

            <div className="relative min-w-[220px] flex-1 sm:flex-initial sm:w-72">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={groupSearch}
                onChange={(e) => setGroupSearch(e.target.value)}
                placeholder="Search groups, rules, or faculties..."
                className="w-full pl-8 pr-7 py-1.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-xs"
              />
              {groupSearch && (
                <button
                  type="button"
                  onClick={() => setGroupSearch('')}
                  className="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          </div>

          <DataTable
            columns={groupColumns}
            data={filteredGroups}
            loading={loadingGroups}
            total={filteredGroups.length}
          />
        </div>
      )}

      {/* Role Edit Modal (Description only for system roles) */}
      {roleModal.open && (
        <div
          className="fixed inset-0 z-[85] flex items-center justify-center bg-slate-900/50 p-4"
          onClick={() => setRoleModal({ open: false, role: null })}
        >
          <div
            className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-base font-bold text-slate-900 dark:text-slate-100">
                Edit Role
              </h3>
              <button
                type="button"
                onClick={() => setRoleModal({ open: false, role: null })}
                className="p-1 text-slate-400"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <form onSubmit={handleSaveRole} className="space-y-4">
              <div>
                <label className="block text-xs font-bold uppercase text-slate-500 mb-1">Role Name</label>
                <input
                  type="text"
                  required
                  disabled={Boolean(roleModal.role?.is_system)}
                  value={roleName}
                  onChange={(e) => setRoleName(e.target.value)}
                  className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-slate-100 dark:bg-slate-950/60 px-3 py-2 text-sm disabled:opacity-75"
                />
                {roleModal.role?.is_system && (
                  <p className="text-[11px] text-slate-500 mt-1">
                    System role identifiers are immutable; only the description can be updated.
                  </p>
                )}
              </div>
              <div>
                <label className="block text-xs font-bold uppercase text-slate-500 mb-1">Description</label>
                <textarea
                  rows={3}
                  value={roleDescription}
                  onChange={(e) => setRoleDescription(e.target.value)}
                  className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm"
                />
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setRoleModal({ open: false, role: null })}
                  className="px-4 py-2 rounded-xl text-sm font-semibold bg-slate-100 dark:bg-slate-800"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={savingRole}
                  className="px-4 py-2 rounded-xl text-sm font-bold bg-indigo-600 text-white"
                >
                  {savingRole ? 'Saving...' : 'Save'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Access Group Create / Edit Modal */}
      {groupModal.open && (
        <div
          className="fixed inset-0 z-[85] flex items-center justify-center bg-slate-900/50 p-4"
          onClick={() => setGroupModal({ open: false, group: null })}
        >
          <div
            className="w-full max-w-3xl max-h-[90vh] overflow-y-auto rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-base font-bold text-slate-900 dark:text-slate-100">
                {groupModal.group ? 'Edit Access Group' : 'Create Access Group'}
              </h3>
              <button
                type="button"
                onClick={() => setGroupModal({ open: false, group: null })}
                className="p-1 text-slate-400"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <form onSubmit={handleSaveGroup} className="space-y-5">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-bold uppercase text-slate-500 mb-1">Group Name *</label>
                  <input
                    type="text"
                    required
                    placeholder="e.g., CS 202407 Intake, IT Security Staff"
                    value={groupName}
                    onChange={(e) => setGroupName(e.target.value)}
                    className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm"
                  />
                </div>
                <div>
                  <label className="block text-xs font-bold uppercase text-slate-500 mb-1">Description</label>
                  <input
                    type="text"
                    placeholder="Who this group grants access to"
                    value={groupDescription}
                    onChange={(e) => setGroupDescription(e.target.value)}
                    className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm"
                  />
                </div>
              </div>

              {/* Whole Roles Picker */}
              <div>
                <div className="flex items-center justify-between mb-2">
                  <label className="text-xs font-bold uppercase text-slate-500">
                    1. Included Whole Roles ({selectedRoleIds.length})
                  </label>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => setSelectedRoleIds(roles.map((r) => r.role_id))}
                      className="text-[11px] font-semibold text-indigo-600 hover:underline"
                    >
                      Select All
                    </button>
                    <button
                      type="button"
                      onClick={() => setSelectedRoleIds([])}
                      className="text-[11px] font-semibold text-slate-500 hover:underline"
                    >
                      Clear
                    </button>
                  </div>
                </div>
                <div className="flex flex-wrap gap-2 p-3 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/60">
                  {roles.map((r) => {
                    const checked = selectedRoleIds.includes(r.role_id);
                    return (
                      <button
                        key={r.role_id}
                        type="button"
                        onClick={() => toggleGroupRole(r.role_id)}
                        className={`px-3 py-1.5 rounded-lg text-xs font-bold border transition-colors ${
                          checked
                            ? 'bg-indigo-600 text-white border-indigo-600'
                            : 'bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-300 border-slate-200 dark:border-slate-700 hover:border-indigo-400'
                        }`}
                      >
                        {r.role_name}
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Dynamic Attribute Rules Builder */}
              <div className="space-y-2.5">
                <div className="flex items-center justify-between">
                  <div>
                    <label className="text-xs font-bold uppercase text-slate-500 flex items-center gap-1.5">
                      <Sparkles className="w-3.5 h-3.5 text-violet-500" />
                      2. Dynamic Membership Rules ({membershipRules.length})
                    </label>
                    <p className="text-[11px] text-slate-500 mt-0.5">
                      Fields inside a rule use <strong>AND</strong>; multiple rule blocks use <strong>OR</strong>. Inactive, graduated/suspended students, and expired visitors are excluded automatically.
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={addRuleRow}
                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-bold bg-violet-600 hover:bg-violet-700 text-white shrink-0"
                  >
                    <Plus className="w-3.5 h-3.5" /> Add Rule
                  </button>
                </div>

                {membershipRules.length === 0 ? (
                  <div className="p-3.5 rounded-xl border border-dashed border-slate-300 dark:border-slate-700 text-xs text-slate-500 text-center">
                    No dynamic attribute rules configured. Click <strong>+ Add Rule</strong> to match by faculty, programme, study level, intake, course, department, or staff type.
                  </div>
                ) : (
                  <div className="space-y-3">
                    {membershipRules.map((rule, idx) => {
                      const programmes = (ruleRefs?.programmes || []).filter(
                        (p) => !rule.faculty_id || p.faculty_id === rule.faculty_id
                      );
                      return (
                        <div
                          key={idx}
                          className="p-3.5 rounded-xl border border-violet-200 dark:border-violet-500/30 bg-violet-50/40 dark:bg-violet-500/5 space-y-3"
                        >
                          <div className="flex items-center justify-between">
                            <span className="text-[11px] font-extrabold uppercase tracking-wider text-violet-700 dark:text-violet-300">
                              {idx > 0 ? `OR — Rule #${idx + 1}` : `Rule #${idx + 1} (All selected fields must match)`}
                            </span>
                            <button
                              type="button"
                              onClick={() => removeRuleRow(idx)}
                              className="inline-flex items-center gap-1 text-[11px] font-bold text-red-600 hover:underline"
                            >
                              <Trash2 className="w-3 h-3" /> Remove
                            </button>
                          </div>

                          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                            <div>
                              <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Role</label>
                              <select
                                value={rule.role_name}
                                onChange={(e) => updateRuleField(idx, { role_name: e.target.value })}
                                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 text-xs"
                              >
                                <option value="">Any role</option>
                                {roles.map((r) => (
                                  <option key={r.role_id} value={r.role_name}>
                                    {r.role_name}
                                  </option>
                                ))}
                              </select>
                            </div>

                            <div>
                              <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Faculty</label>
                              <select
                                value={rule.faculty_id}
                                onChange={(e) => updateRuleField(idx, { faculty_id: e.target.value })}
                                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 text-xs"
                              >
                                <option value="">Any faculty</option>
                                {(ruleRefs?.faculties || []).map((f) => (
                                  <option key={f.faculty_id} value={f.faculty_id}>
                                    {f.faculty_name}
                                  </option>
                                ))}
                              </select>
                            </div>

                            <div>
                              <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Programme</label>
                              <select
                                value={rule.programme_id}
                                onChange={(e) => updateRuleField(idx, { programme_id: e.target.value })}
                                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 text-xs"
                              >
                                <option value="">Any programme</option>
                                {programmes.map((p) => (
                                  <option key={p.programme_id} value={p.programme_id}>
                                    {p.programme_name} ({p.study_level || 'DEGREE'})
                                  </option>
                                ))}
                              </select>
                            </div>

                            <div>
                              <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Study Level</label>
                              <select
                                value={rule.study_level}
                                onChange={(e) => updateRuleField(idx, { study_level: e.target.value })}
                                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 text-xs"
                              >
                                <option value="">Any level</option>
                                {STUDY_LEVELS.map((lvl) => (
                                  <option key={lvl} value={lvl}>
                                    {lvl}
                                  </option>
                                ))}
                              </select>
                            </div>

                            <div>
                              <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Intake (6 digits)</label>
                              <input
                                type="text"
                                maxLength={6}
                                placeholder="e.g. 202407"
                                value={rule.intake}
                                onChange={(e) => updateRuleField(idx, { intake: e.target.value.replace(/\D/g, '').slice(0, 6) })}
                                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 text-xs font-mono"
                              />
                            </div>

                            <div>
                              <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Enrolled Course</label>
                              <select
                                value={rule.course_id}
                                onChange={(e) => updateRuleField(idx, { course_id: e.target.value })}
                                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 text-xs"
                              >
                                <option value="">Any / none</option>
                                {(ruleRefs?.courses || []).map((c) => (
                                  <option key={c.course_id} value={String(c.course_id)}>
                                    {c.course_code} — {c.course_name}
                                  </option>
                                ))}
                              </select>
                            </div>

                            <div>
                              <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Course Semester</label>
                              <input
                                type="text"
                                maxLength={6}
                                disabled={!rule.course_id}
                                placeholder={rule.course_id ? 'Optional (202607)' : 'Select course first'}
                                value={rule.semester}
                                onChange={(e) => updateRuleField(idx, { semester: e.target.value.replace(/\D/g, '').slice(0, 6) })}
                                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 text-xs font-mono disabled:opacity-50"
                              />
                            </div>

                            <div>
                              <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Department</label>
                              <select
                                value={rule.department_id}
                                onChange={(e) => updateRuleField(idx, { department_id: e.target.value })}
                                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 text-xs"
                              >
                                <option value="">Any department</option>
                                {(ruleRefs?.departments || []).map((d) => (
                                  <option key={d.department_id} value={d.department_id}>
                                    {d.department_name}
                                  </option>
                                ))}
                              </select>
                            </div>

                            <div>
                              <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Staff Type</label>
                              <select
                                value={rule.staff_type}
                                onChange={(e) => updateRuleField(idx, { staff_type: e.target.value })}
                                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 text-xs"
                              >
                                <option value="">Any staff type</option>
                                {STAFF_TYPES.map((st) => (
                                  <option key={st} value={st}>
                                    {st}
                                  </option>
                                ))}
                              </select>
                            </div>

                            <div className="sm:col-span-3">
                              <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Position Keyword (Optional)</label>
                              <input
                                type="text"
                                placeholder="e.g. Lab Technician, Senior Lecturer"
                                value={rule.position_contains}
                                onChange={(e) => updateRuleField(idx, { position_contains: e.target.value })}
                                className="w-full rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 text-xs"
                              />
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              {/* Individual User Overrides Picker */}
              <div>
                <label className="block text-xs font-bold uppercase text-slate-500 mb-2">
                  3. Individual User Overrides ({selectedUsers.length})
                </label>

                {selectedUsers.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 mb-2.5">
                    {selectedUsers.map((u) => (
                      <span
                        key={u.user_id}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold bg-emerald-50 dark:bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-500/30"
                      >
                        <span>{u.full_name}</span>
                        <span className="text-[10px] opacity-70 font-mono">({u.email})</span>
                        <button
                          type="button"
                          onClick={() => removeUserFromGroup(u.user_id)}
                          className="hover:text-red-600"
                          aria-label={`Remove ${u.full_name}`}
                        >
                          <X className="w-3 h-3" />
                        </button>
                      </span>
                    ))}
                  </div>
                )}

                <div className="relative">
                  <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
                  <input
                    type="text"
                    value={userQuery}
                    onChange={(e) => setUserQuery(e.target.value)}
                    placeholder="Search users by name or email to add exception..."
                    className="w-full pl-9 pr-3 py-2 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 text-sm"
                  />
                </div>

                <div className="mt-2 max-h-36 overflow-y-auto rounded-xl border border-slate-200 dark:border-slate-800 divide-y divide-slate-100 dark:divide-slate-800">
                  {userCandidates.length === 0 ? (
                    <div className="p-3 text-xs text-slate-400 text-center">
                      {userQuery.trim() ? 'No matching users found.' : 'All loaded users are already added.'}
                    </div>
                  ) : (
                    userCandidates.map((u) => (
                      <button
                        key={u.user_id}
                        type="button"
                        onClick={() => addUserToGroup(u)}
                        className="w-full px-3 py-2 flex items-center justify-between text-left hover:bg-slate-50 dark:hover:bg-slate-800/50 transition-colors"
                      >
                        <div>
                          <div className="text-xs font-bold text-slate-900 dark:text-slate-100">{u.full_name}</div>
                          <div className="text-[11px] font-mono text-slate-500">{u.email}</div>
                        </div>
                        <span className="inline-flex items-center gap-1 text-[11px] font-bold text-indigo-600 dark:text-indigo-400">
                          <UserPlus className="w-3.5 h-3.5" /> Add
                        </span>
                      </button>
                    ))
                  )}
                </div>
              </div>

              {/* Live Matched Users Preview */}
              <div className="p-3.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 text-xs font-bold text-slate-800 dark:text-slate-200">
                    <UserCheck className="w-4 h-4 text-emerald-600 dark:text-emerald-400" />
                    {previewLoading ? (
                      <span>Calculating matched active users...</span>
                    ) : previewError ? (
                      <span className="text-red-600">{previewError}</span>
                    ) : (
                      <span>
                        Live Preview: <strong>{previewData?.total_matched ?? 0}</strong> active user{(previewData?.total_matched ?? 0) === 1 ? '' : 's'} matched
                      </span>
                    )}
                  </div>

                  {!previewLoading && !previewError && previewData && (
                    <div className="flex items-center gap-2 text-[11px] text-slate-500">
                      <span>Roles: {previewData.role_matched_count}</span>
                      <span>· Rules: {previewData.dynamic_matched_count}</span>
                      <span>· Overrides: {previewData.static_user_count}</span>
                      {previewData.sample_users?.length > 0 && (
                        <button
                          type="button"
                          onClick={() => setShowSampleUsers((v) => !v)}
                          className="ml-1 font-bold text-indigo-600 dark:text-indigo-400 hover:underline"
                        >
                          {showSampleUsers ? 'Hide sample' : 'View sample'}
                        </button>
                      )}
                    </div>
                  )}
                </div>

                {showSampleUsers && previewData?.sample_users?.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 pt-1 border-t border-slate-200 dark:border-slate-800">
                    {previewData.sample_users.map((u) => (
                      <span
                        key={u.user_id}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 text-[11px]"
                      >
                        <span className="font-semibold text-slate-800 dark:text-slate-200">{u.full_name}</span>
                        <span className="text-slate-400 font-mono">{u.email}</span>
                      </span>
                    ))}
                  </div>
                )}
              </div>

              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setGroupModal({ open: false, group: null })}
                  className="px-4 py-2 rounded-xl text-sm font-semibold bg-slate-100 dark:bg-slate-800"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={savingGroup}
                  className="px-4 py-2 rounded-xl text-sm font-bold bg-indigo-600 text-white"
                >
                  {savingGroup ? 'Saving...' : 'Save Group'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={Boolean(deleteRoleTarget)}
        title="Delete Legacy Role"
        message={`Delete role "${deleteRoleTarget?.role_name}"? Roles assigned to active users cannot be deleted.`}
        confirmLabel="Delete"
        onConfirm={handleDeleteRole}
        onCancel={() => setDeleteRoleTarget(null)}
      />

      <ConfirmDialog
        open={Boolean(deleteGroupTarget)}
        title="Delete Access Group"
        message={`Delete access group "${deleteGroupTarget?.group_name}"? It will be unassigned from ${deleteGroupTarget?.node_count || 0} room(s) and ${deleteGroupTarget?.device_count || 0} device(s).`}
        confirmLabel="Delete"
        onConfirm={handleDeleteGroup}
        onCancel={() => setDeleteGroupTarget(null)}
      />
    </div>
  );
}
