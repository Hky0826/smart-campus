import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  CalendarClock,
  Check,
  CheckCheck,
  MapPin,
  Pencil,
  Plus,
  Search,
  Trash2,
  X,
  XCircle,
} from 'lucide-react';
import { cloudApi, formatDateTime } from '../lib/cloudApi';
import { DataTable } from '../components/ui/DataTable';
import { StatusBadge } from '../components/ui/StatusBadge';
import { ConfirmDialog } from '../components/ui/ConfirmDialog';
import { useToast } from '../providers/ToastProvider';

const STATUS_OPTIONS = ['PENDING', 'CONFIRMED', 'COMPLETED', 'CANCELLED'];

function utcToMytInput(value) {
  if (!value) return '';
  let str = String(value).trim();
  if (/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(str) && !/(Z|[+-]\d{2}:?\d{2})$/i.test(str)) {
    str = str.replace(' ', 'T') + 'Z';
  }
  const d = new Date(str);
  if (Number.isNaN(d.getTime())) return '';
  // Format in Asia/Kuala_Lumpur (UTC+8) as YYYY-MM-DDTHH:mm
  const mytMs = d.getTime() + 8 * 60 * 60 * 1000;
  return new Date(mytMs).toISOString().slice(0, 16);
}

function defaultMytInput() {
  const nowPlus30 = new Date(Date.now() + 30 * 60 * 1000);
  const mytMs = nowPlus30.getTime() + 8 * 60 * 60 * 1000;
  return new Date(mytMs).toISOString().slice(0, 16);
}

function mytInputToUtcIso(localVal) {
  if (!localVal) return null;
  // Interpret YYYY-MM-DDTHH:mm as Asia/Kuala_Lumpur (+08:00) and convert to UTC ISO
  const withOffset = `${localVal}:00+08:00`;
  const d = new Date(withOffset);
  if (Number.isNaN(d.getTime())) return null;
  return d.toISOString();
}

function UserPicker({ label, selectedUser, onSelect, excludeUserId, disabled = false }) {
  const [queryText, setQueryText] = useState('');
  const [open, setOpen] = useState(false);

  const { data } = useQuery({
    queryKey: ['appointment-user-picker', queryText],
    queryFn: () =>
      cloudApi.get('/api/iam/users/paginated', {
        page: 1,
        page_size: 15,
        q: queryText.trim(),
        status: 'ACTIVE',
      }),
    enabled: !disabled && open,
    staleTime: 15_000,
  });

  const candidates = useMemo(() => {
    const items = Array.isArray(data?.items) ? data.items : [];
    return items.filter((u) => u.is_active !== false && u.user_id !== excludeUserId);
  }, [data, excludeUserId]);

  if (disabled && selectedUser) {
    return (
      <div>
        <label className="block text-xs font-bold uppercase tracking-wider text-slate-500 mb-1.5">{label}</label>
        <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-100 dark:bg-slate-800/60 px-3 py-2 text-sm text-slate-700 dark:text-slate-300">
          <span className="font-semibold">{selectedUser.full_name || `User #${selectedUser.user_id}`}</span>
          {selectedUser.email && <span className="text-xs text-slate-500 ml-2">({selectedUser.email})</span>}
        </div>
      </div>
    );
  }

  return (
    <div className="relative">
      <label className="block text-xs font-bold uppercase tracking-wider text-slate-500 mb-1.5">{label}</label>
      {selectedUser ? (
        <div className="flex items-center justify-between gap-2 rounded-xl border border-indigo-200 dark:border-indigo-500/40 bg-indigo-50/60 dark:bg-indigo-500/10 px-3 py-2">
          <div className="min-w-0">
            <div className="text-sm font-semibold text-slate-900 dark:text-slate-100 truncate">
              {selectedUser.full_name} <span className="font-mono text-xs text-slate-500">#{selectedUser.user_id}</span>
            </div>
            <div className="text-xs text-slate-500 truncate">{selectedUser.email}</div>
          </div>
          <button
            type="button"
            onClick={() => {
              onSelect(null);
              setQueryText('');
              setOpen(true);
            }}
            className="p-1 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-slate-200"
            aria-label={`Clear ${label}`}
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      ) : (
        <div className="relative">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={queryText}
            onFocus={() => setOpen(true)}
            onBlur={() => setTimeout(() => setOpen(false), 180)}
            onChange={(e) => {
              setQueryText(e.target.value);
              setOpen(true);
            }}
            placeholder={`Search ${label.toLowerCase()} by name or email...`}
            className="w-full pl-9 pr-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 text-sm text-slate-900 dark:text-slate-100 focus:outline-none focus:border-indigo-500"
          />
          {open && (
            <div className="absolute z-30 mt-1 w-full max-h-52 overflow-y-auto rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-xl divide-y divide-slate-100 dark:divide-slate-800">
              {candidates.length === 0 ? (
                <div className="px-3 py-2.5 text-xs text-slate-500">No matching active users found.</div>
              ) : (
                candidates.map((u) => (
                  <button
                    key={u.user_id}
                    type="button"
                    onMouseDown={(e) => {
                      e.preventDefault();
                      onSelect(u);
                      setOpen(false);
                    }}
                    className="w-full text-left px-3 py-2 hover:bg-indigo-50 dark:hover:bg-indigo-500/10 transition-colors"
                  >
                    <div className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                      {u.full_name} <span className="font-mono text-xs text-slate-400">#{u.user_id}</span>
                    </div>
                    <div className="text-xs text-slate-500 flex items-center justify-between gap-2">
                      <span className="truncate">{u.email}</span>
                      {Array.isArray(u.roles) && u.roles.length > 0 && (
                        <span className="shrink-0 font-mono text-[10px] uppercase text-indigo-600 dark:text-indigo-400">
                          {u.roles.map((r) => r.role_name || r).join(', ')}
                        </span>
                      )}
                    </div>
                  </button>
                ))
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function AppointmentFormModal({ open, initial, nodes, onClose, onSaved }) {
  const toast = useToast();
  const isEdit = Boolean(initial?.appointment_id);
  const [guest, setGuest] = useState(null);
  const [host, setHost] = useState(null);
  const [scheduledAt, setScheduledAt] = useState(defaultMytInput());
  const [durationMinutes, setDurationMinutes] = useState(30);
  const [nodeId, setNodeId] = useState('');
  const [status, setStatus] = useState('CONFIRMED');
  const [purpose, setPurpose] = useState('');
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!open) return;
    if (initial) {
      setGuest({
        user_id: initial.guest_user_id,
        full_name: initial.guest_name || `User #${initial.guest_user_id}`,
        email: initial.guest_email || '',
      });
      setHost({
        user_id: initial.host_user_id,
        full_name: initial.host_name || `User #${initial.host_user_id}`,
        email: initial.host_email || '',
      });
      setScheduledAt(utcToMytInput(initial.scheduled_at) || defaultMytInput());
      setDurationMinutes(initial.duration_minutes || 30);
      setNodeId(initial.node_id != null ? String(initial.node_id) : '');
      setStatus(initial.status || 'PENDING');
      setPurpose(initial.purpose || '');
    } else {
      setGuest(null);
      setHost(null);
      setScheduledAt(defaultMytInput());
      setDurationMinutes(30);
      setNodeId('');
      setStatus('CONFIRMED');
      setPurpose('');
    }
  }, [open, initial]);

  if (!open) return null;

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!isEdit && (!guest || !host)) {
      toast.error('Please select both a guest and a host.');
      return;
    }
    if (!isEdit && guest.user_id === host.user_id) {
      toast.error('Guest and host must be two different users.');
      return;
    }
    const utcIso = mytInputToUtcIso(scheduledAt);
    if (!utcIso) {
      toast.error('Please choose a valid appointment date and time.');
      return;
    }
    const parsedDuration = parseInt(durationMinutes, 10);
    if (!parsedDuration || parsedDuration <= 0 || parsedDuration > 480) {
      toast.error('Duration must be between 1 and 480 minutes.');
      return;
    }

    setSubmitting(true);
    try {
      const parsedNodeId = nodeId ? parseInt(nodeId, 10) : null;
      if (isEdit) {
        await cloudApi.put(`/api/academics/appointments/${initial.appointment_id}`, {
          scheduled_at: utcIso,
          duration_minutes: parsedDuration,
          node_id: parsedNodeId,
          status,
          purpose: purpose.trim() || null,
        });
        toast.success(`Appointment #${initial.appointment_id} updated.`);
      } else {
        await cloudApi.post('/api/academics/appointments', {
          guest_user_id: guest.user_id,
          host_user_id: host.user_id,
          scheduled_at: utcIso,
          duration_minutes: parsedDuration,
          node_id: parsedNodeId,
          status,
          purpose: purpose.trim() || null,
          host_email: host.email || null,
        });
        toast.success('Appointment scheduled successfully.');
      }
      onSaved?.();
      onClose?.();
    } catch (err) {
      toast.error(err?.message || 'Failed to save appointment.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-[80] flex items-center justify-center bg-slate-900/50 dark:bg-slate-950/75 backdrop-blur-xs p-4"
      onClick={() => !submitting && onClose?.()}
      role="dialog"
      aria-modal="true"
    >
      <div
        className="w-full max-w-lg rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl max-h-[90vh] overflow-y-auto"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between pb-4 border-b border-slate-200 dark:border-slate-800">
          <div>
            <h2 className="text-lg font-extrabold text-slate-900 dark:text-slate-100">
              {isEdit ? `Edit Appointment #${initial.appointment_id}` : 'Schedule Appointment'}
            </h2>
            <p className="text-xs text-slate-500 mt-0.5">
              Confirmed appointments allow participants to locate each other via the chatbot during the active window.
            </p>
          </div>
          <button
            type="button"
            disabled={submitting}
            onClick={onClose}
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-slate-200"
            aria-label="Close modal"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4 mt-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <UserPicker
              label="Guest"
              selectedUser={guest}
              onSelect={setGuest}
              excludeUserId={host?.user_id}
              disabled={isEdit}
            />
            <UserPicker
              label="Host"
              selectedUser={host}
              onSelect={setHost}
              excludeUserId={guest?.user_id}
              disabled={isEdit}
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-xs font-bold uppercase tracking-wider text-slate-500 mb-1.5">
                Date &amp; Time (MYT)
              </label>
              <input
                type="datetime-local"
                required
                value={scheduledAt}
                onChange={(e) => setScheduledAt(e.target.value)}
                className="w-full rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm text-slate-900 dark:text-slate-100 focus:outline-none focus:border-indigo-500"
              />
            </div>
            <div>
              <label className="block text-xs font-bold uppercase tracking-wider text-slate-500 mb-1.5">
                Duration (Minutes)
              </label>
              <input
                type="number"
                min={5}
                max={480}
                step={5}
                required
                value={durationMinutes}
                onChange={(e) => setDurationMinutes(e.target.value)}
                className="w-full rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm text-slate-900 dark:text-slate-100 focus:outline-none focus:border-indigo-500"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label className="block text-xs font-bold uppercase tracking-wider text-slate-500 mb-1.5">
                Meeting Location (Optional)
              </label>
              <select
                value={nodeId}
                onChange={(e) => setNodeId(e.target.value)}
                className="w-full rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm text-slate-900 dark:text-slate-100 focus:outline-none focus:border-indigo-500"
              >
                <option value="">No fixed room (TBD)</option>
                {nodes.map((n) => (
                  <option key={n.node_id} value={String(n.node_id)}>
                    {n.room_label || `Node #${n.node_id}`}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs font-bold uppercase tracking-wider text-slate-500 mb-1.5">
                Status
              </label>
              <select
                value={status}
                onChange={(e) => setStatus(e.target.value)}
                className="w-full rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm text-slate-900 dark:text-slate-100 focus:outline-none focus:border-indigo-500"
              >
                {STATUS_OPTIONS.map((st) => (
                  <option key={st} value={st}>
                    {st}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div>
            <label className="block text-xs font-bold uppercase tracking-wider text-slate-500 mb-1.5">
              Purpose / Notes
            </label>
            <textarea
              rows={3}
              value={purpose}
              onChange={(e) => setPurpose(e.target.value)}
              placeholder="e.g., FYP consultation, lab tour, project review..."
              className="w-full rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm text-slate-900 dark:text-slate-100 focus:outline-none focus:border-indigo-500"
            />
          </div>

          <div className="flex items-center justify-end gap-2.5 pt-4 border-t border-slate-200 dark:border-slate-800">
            <button
              type="button"
              disabled={submitting}
              onClick={onClose}
              className="px-4 py-2 rounded-xl text-sm font-semibold text-slate-700 dark:text-slate-300 bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="px-4 py-2 rounded-xl text-sm font-bold text-white bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50"
            >
              {submitting ? 'Saving...' : isEdit ? 'Save Changes' : 'Create Appointment'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

export function AppointmentsPage() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [modalOpen, setModalOpen] = useState(false);
  const [editingAppointment, setEditingAppointment] = useState(null);
  const [deletingAppointment, setDeletingAppointment] = useState(null);
  const [busyId, setBusyId] = useState(null);

  const { data: appointments = [], isLoading } = useQuery({
    queryKey: ['appointments'],
    queryFn: () => cloudApi.get('/api/academics/appointments'),
  });

  const { data: nodes = [] } = useQuery({
    queryKey: ['ref-nodes'],
    queryFn: () => cloudApi.get('/api/refs/nodes'),
    staleTime: 60_000,
  });

  const refresh = () => queryClient.invalidateQueries({ queryKey: ['appointments'] });

  const stats = useMemo(() => {
    const list = Array.isArray(appointments) ? appointments : [];
    return {
      total: list.length,
      confirmed: list.filter((a) => a.status === 'CONFIRMED').length,
      pending: list.filter((a) => a.status === 'PENDING').length,
      completed: list.filter((a) => a.status === 'COMPLETED').length,
    };
  }, [appointments]);

  const rows = useMemo(() => {
    const list = Array.isArray(appointments) ? appointments : [];
    const q = search.trim().toLowerCase();
    return list.filter((item) => {
      if (statusFilter !== 'ALL' && String(item.status || '').toUpperCase() !== statusFilter) {
        return false;
      }
      if (!q) return true;
      return [
        item.appointment_id,
        item.guest_name,
        item.guest_email,
        item.guest_user_id,
        item.host_name,
        item.host_email,
        item.host_user_id,
        item.location_label,
        item.building_name,
        item.purpose,
        item.status,
      ]
        .filter((v) => v != null)
        .join(' ')
        .toLowerCase()
        .includes(q);
    });
  }, [appointments, search, statusFilter]);

  const handleStatusChange = async (appt, nextStatus) => {
    setBusyId(appt.appointment_id);
    try {
      await cloudApi.put(`/api/academics/appointments/${appt.appointment_id}`, {
        status: nextStatus,
      });
      toast.success(`Appointment #${appt.appointment_id} marked ${nextStatus.toLowerCase()}.`);
      refresh();
    } catch (err) {
      toast.error(err?.message || 'Failed to update status.');
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async () => {
    if (!deletingAppointment) return;
    setBusyId(deletingAppointment.appointment_id);
    try {
      await cloudApi.delete(`/api/academics/appointments/${deletingAppointment.appointment_id}`);
      toast.success(`Appointment #${deletingAppointment.appointment_id} deleted.`);
      setDeletingAppointment(null);
      refresh();
    } catch (err) {
      toast.error(err?.message || 'Failed to delete appointment.');
    } finally {
      setBusyId(null);
    }
  };

  const statusVariant = (st) => {
    const upper = String(st || '').toUpperCase();
    if (upper === 'CONFIRMED' || upper === 'APPROVED' || upper === 'COMPLETED') return 'success';
    if (upper === 'CANCELLED' || upper === 'REJECTED') return 'danger';
    return 'warning';
  };

  const columns = useMemo(
    () => [
      {
        id: 'id',
        header: 'ID',
        cell: ({ row }) => (
          <span className="font-mono text-xs text-slate-500">#{row.original.appointment_id}</span>
        ),
      },
      {
        id: 'when',
        header: 'Scheduled (MYT)',
        cell: ({ row }) => (
          <div className="space-y-0.5">
            <div className="text-xs font-mono text-slate-700 dark:text-slate-300 tabular-nums whitespace-nowrap">
              {formatDateTime(row.original.scheduled_at)}
            </div>
            <div className="text-[11px] text-slate-500">
              {row.original.duration_minutes || 30} min
            </div>
          </div>
        ),
      },
      {
        id: 'participants',
        header: 'Participants',
        cell: ({ row }) => {
          const r = row.original;
          return (
            <div className="text-xs space-y-1">
              <div>
                <span className="text-slate-500">Guest:</span>{' '}
                <span className="font-semibold text-slate-800 dark:text-slate-200">
                  {r.guest_name || `User #${r.guest_user_id}`}
                </span>{' '}
                <span className="font-mono text-[11px] text-slate-400">#{r.guest_user_id}</span>
              </div>
              <div>
                <span className="text-slate-500">Host:</span>{' '}
                <span className="font-semibold text-slate-800 dark:text-slate-200">
                  {r.host_name || `User #${r.host_user_id}`}
                </span>{' '}
                <span className="font-mono text-[11px] text-slate-400">#{r.host_user_id}</span>
              </div>
            </div>
          );
        },
      },
      {
        id: 'location',
        header: 'Location',
        cell: ({ row }) => {
          const r = row.original;
          if (!r.location_label) {
            return <span className="text-xs text-slate-400">TBD</span>;
          }
          const sub = [r.building_name, r.floor_level != null ? `L${r.floor_level}` : null]
            .filter(Boolean)
            .join(' · ');
          return (
            <div className="text-xs">
              <div className="inline-flex items-center gap-1 font-medium text-slate-800 dark:text-slate-200">
                <MapPin className="w-3 h-3 text-indigo-500 shrink-0" />
                <span>{r.location_label}</span>
              </div>
              {sub && <div className="text-[11px] text-slate-500 pl-4">{sub}</div>}
            </div>
          );
        },
      },
      {
        id: 'purpose',
        header: 'Purpose',
        cell: ({ row }) => (
          <span className="text-sm text-slate-800 dark:text-slate-200 line-clamp-2 max-w-[220px]">
            {row.original.purpose || '—'}
          </span>
        ),
      },
      {
        id: 'status',
        header: 'Status',
        cell: ({ row }) => (
          <StatusBadge variant={statusVariant(row.original.status)} dot>
            {row.original.status || 'PENDING'}
          </StatusBadge>
        ),
      },
      {
        id: 'actions',
        header: 'Actions',
        cell: ({ row }) => {
          const r = row.original;
          const isBusy = busyId === r.appointment_id;
          return (
            <div className="flex items-center gap-1">
              {r.status === 'PENDING' && (
                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() => handleStatusChange(r, 'CONFIRMED')}
                  title="Confirm appointment"
                  className="p-1.5 rounded-lg text-emerald-600 hover:bg-emerald-50 dark:text-emerald-400 dark:hover:bg-emerald-500/10 disabled:opacity-40"
                >
                  <Check className="w-4 h-4" />
                </button>
              )}
              {r.status === 'CONFIRMED' && (
                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() => handleStatusChange(r, 'COMPLETED')}
                  title="Mark completed"
                  className="p-1.5 rounded-lg text-indigo-600 hover:bg-indigo-50 dark:text-indigo-400 dark:hover:bg-indigo-500/10 disabled:opacity-40"
                >
                  <CheckCheck className="w-4 h-4" />
                </button>
              )}
              {(r.status === 'PENDING' || r.status === 'CONFIRMED') && (
                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() => handleStatusChange(r, 'CANCELLED')}
                  title="Cancel appointment"
                  className="p-1.5 rounded-lg text-amber-600 hover:bg-amber-50 dark:text-amber-400 dark:hover:bg-amber-500/10 disabled:opacity-40"
                >
                  <XCircle className="w-4 h-4" />
                </button>
              )}
              <button
                type="button"
                disabled={isBusy}
                onClick={() => {
                  setEditingAppointment(r);
                  setModalOpen(true);
                }}
                title="Edit appointment"
                className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 hover:bg-slate-100 dark:hover:text-slate-100 dark:hover:bg-slate-800 disabled:opacity-40"
              >
                <Pencil className="w-4 h-4" />
              </button>
              <button
                type="button"
                disabled={isBusy}
                onClick={() => setDeletingAppointment(r)}
                title="Delete appointment"
                className="p-1.5 rounded-lg text-red-500 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-500/10 disabled:opacity-40"
              >
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
          );
        },
      },
    ],
    [busyId]
  );

  const hasFilters = Boolean(search.trim() || statusFilter !== 'ALL');

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-xl bg-indigo-50 dark:bg-indigo-500/15 text-indigo-600 dark:text-indigo-400">
            <CalendarClock className="w-5 h-5" />
          </div>
          <div>
            <h1 className="text-2xl font-extrabold text-slate-900 dark:text-slate-100 tracking-tight">
              Appointments
            </h1>
            <p className="text-xs text-slate-500">
              Schedule and manage campus appointments. Confirmed appointments unlock live location sharing between participants during the active window.
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => {
            setEditingAppointment(null);
            setModalOpen(true);
          }}
          className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-bold shadow-sm transition-colors"
        >
          <Plus className="w-4 h-4" />
          New Appointment
        </button>
      </div>

      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        {[
          { label: 'Total', value: stats.total, accent: 'text-slate-900 dark:text-slate-100' },
          { label: 'Confirmed', value: stats.confirmed, accent: 'text-emerald-600 dark:text-emerald-400' },
          { label: 'Pending', value: stats.pending, accent: 'text-amber-600 dark:text-amber-400' },
          { label: 'Completed', value: stats.completed, accent: 'text-indigo-600 dark:text-indigo-400' },
        ].map((card) => (
          <div
            key={card.label}
            className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 px-4 py-3"
          >
            <div className="text-[11px] font-bold uppercase tracking-wider text-slate-500">{card.label}</div>
            <div className={`text-2xl font-extrabold mt-0.5 tabular-nums ${card.accent}`}>{card.value}</div>
          </div>
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-2.5 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-3.5">
        <div className="relative flex-1 min-w-[200px] max-w-sm">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search participant, room, purpose, ID..."
            className="w-full pl-9 pr-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-sm"
          />
        </div>
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          aria-label="Filter by status"
          className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 px-3 py-1.5 text-xs font-semibold"
        >
          <option value="ALL">All Statuses</option>
          {STATUS_OPTIONS.map((st) => (
            <option key={st} value={st}>
              {st}
            </option>
          ))}
        </select>
        {hasFilters && (
          <button
            type="button"
            onClick={() => {
              setSearch('');
              setStatusFilter('ALL');
            }}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-xl text-xs font-bold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <X className="w-3.5 h-3.5" /> Clear
          </button>
        )}
      </div>

      <DataTable
        columns={columns}
        data={rows}
        loading={isLoading}
        total={rows.length}
        page={1}
        pageSize={Math.max(rows.length, 25)}
        totalPages={1}
      />

      <AppointmentFormModal
        open={modalOpen}
        initial={editingAppointment}
        nodes={Array.isArray(nodes) ? nodes : []}
        onClose={() => {
          setModalOpen(false);
          setEditingAppointment(null);
        }}
        onSaved={refresh}
      />

      <ConfirmDialog
        open={Boolean(deletingAppointment)}
        title="Delete Appointment"
        message={
          deletingAppointment
            ? `Delete appointment #${deletingAppointment.appointment_id} between ${deletingAppointment.guest_name || `User #${deletingAppointment.guest_user_id}`} and ${deletingAppointment.host_name || `User #${deletingAppointment.host_user_id}`}?`
            : ''
        }
        confirmLabel="Delete"
        variant="danger"
        busy={busyId === deletingAppointment?.appointment_id}
        onConfirm={handleDelete}
        onCancel={() => setDeletingAppointment(null)}
      />
    </div>
  );
}
