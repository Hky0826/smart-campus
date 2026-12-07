import { useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Edit3, Plus, RotateCw, Search, Trash2, X } from 'lucide-react';
import { cloudApi, formatDateTime } from '../lib/cloudApi';
import { useToast } from '../providers/ToastProvider';
import { DataTable } from '../components/ui/DataTable';
import { StatusBadge } from '../components/ui/StatusBadge';
import { ConfirmDialog } from '../components/ui/ConfirmDialog';

const TABS = [
  { id: 'courses', label: 'Courses' },
  { id: 'enrollments', label: 'Enrollments' },
  { id: 'timetables', label: 'Timetables' },
  { id: 'notifications', label: 'Notifications' },
  { id: 'faculties', label: 'Faculties' },
  { id: 'departments', label: 'Departments' },
  { id: 'programmes', label: 'Programmes' },
];

const STUDY_LEVELS = ['FOUNDATION', 'DIPLOMA', 'DEGREE', 'MASTER', 'PHD', 'OTHER'];
const COURSE_LEVELS = ['UNDERGRADUATE', 'POSTGRADUATE'];
const ENROLLMENT_STATUSES = ['ENROLLED', 'WITHDRAWN', 'COMPLETED', 'FAILED'];
const DAYS_OF_WEEK = ['MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY', 'SATURDAY', 'SUNDAY'];

const inputCls =
  'w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm text-slate-900 dark:text-slate-100';
const labelCls = 'block text-xs font-bold uppercase text-slate-500 mb-1';

export function AcademicsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const activeTab = searchParams.get('tab') || 'courses';
  const page = Math.max(1, parseInt(searchParams.get('page') || '1', 10));
  const pageSize = [10, 25, 50, 100].includes(parseInt(searchParams.get('page_size') || '25', 10))
    ? parseInt(searchParams.get('page_size') || '25', 10)
    : 25;
  const [search, setSearch] = useState('');

  const queryClient = useQueryClient();
  const toast = useToast();

  // Modal state for CRUD across tabs
  const [modal, setModal] = useState({ open: false, tab: null, record: null });
  const [form, setForm] = useState({});
  const [saving, setSaving] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState(null);

  const setTab = (tabId) => {
    setSearch('');
    setSearchParams(new URLSearchParams({ tab: tabId, page: '1' }), { replace: true });
  };

  const isPaginated = activeTab === 'enrollments' || activeTab === 'notifications';

  const { data, isLoading } = useQuery({
    queryKey: ['academics', activeTab, page, pageSize, isPaginated ? search : ''],
    queryFn: () => {
      if (activeTab === 'enrollments') return cloudApi.get('/api/academics/enrollments/paginated', { page, page_size: pageSize, q: search });
      if (activeTab === 'notifications') return cloudApi.get('/api/academics/notifications/paginated', { page, page_size: pageSize, q: search });
      const epMap = {
        courses: '/api/academics/courses',
        timetables: '/api/academics/timetables',
        faculties: '/api/refs/faculties',
        departments: '/api/refs/departments',
        programmes: '/api/refs/programmes',
      };
      return cloudApi.get(epMap[activeTab] || '/api/academics/courses');
    },
    placeholderData: (prev) => prev,
  });

  // Reference datasets for form selectors (load students separately so large student rosters do not block staff/faculty selectors)
  const { data: refs } = useQuery({
    queryKey: ['academics-crud-refs'],
    queryFn: async () => {
      const [faculties, departments, programmes, courses, staff, lecturers, nodes] = await Promise.all([
        cloudApi.get('/api/refs/faculties'),
        cloudApi.get('/api/refs/departments'),
        cloudApi.get('/api/refs/programmes'),
        cloudApi.get('/api/academics/courses'),
        cloudApi.get('/api/iam/staff'),
        cloudApi.get('/api/iam/lecturers'),
        cloudApi.get('/api/refs/nodes'),
      ]);
      return { faculties, departments, programmes, courses, staff, lecturers, nodes };
    },
    staleTime: 30_000,
  });

  const { data: studentsRef } = useQuery({
    queryKey: ['academics-students-ref'],
    queryFn: () => cloudApi.get('/api/iam/students'),
    enabled: activeTab === 'enrollments' || modal?.tab === 'enrollments',
    staleTime: 30_000,
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['academics'] });
    queryClient.invalidateQueries({ queryKey: ['academics-crud-refs'] });
    queryClient.invalidateQueries({ queryKey: ['academics-students-ref'] });
    queryClient.invalidateQueries({ queryKey: ['iam-refs'] });
    queryClient.invalidateQueries({ queryKey: ['access-group-rule-refs'] });
  };

  const rows = useMemo(() => {
    if (isPaginated) return data?.items ?? [];
    const list = Array.isArray(data) ? data : [];
    const q = search.trim().toLowerCase();
    if (!q) return list;
    return list.filter((item) => JSON.stringify(item).toLowerCase().includes(q));
  }, [data, isPaginated, search]);

  const openModal = (tabId, record = null) => {
    if (tabId === 'faculties') {
      setForm({
        faculty_id: record?.faculty_id || '',
        faculty_name: record?.faculty_name || '',
        dean_id: record?.dean_id || '',
      });
    } else if (tabId === 'departments') {
      setForm({
        department_id: record?.department_id || '',
        department_name: record?.department_name || '',
        manager_id: record?.manager_id || '',
      });
    } else if (tabId === 'programmes') {
      setForm({
        programme_id: record?.programme_id || '',
        programme_name: record?.programme_name || '',
        faculty_id: record?.faculty_id || '',
        study_level: record?.study_level || 'DEGREE',
        hop_id: record?.hop_id || '',
      });
    } else if (tabId === 'courses') {
      setForm({
        course_code: record?.course_code || '',
        course_name: record?.course_name || '',
        credit_hours: record?.credit_hours ?? 3,
        programme_id: record?.programme_id || '',
        course_level: record?.course_level || 'UNDERGRADUATE',
        is_active: record ? Boolean(record.is_active) : true,
      });
    } else if (tabId === 'enrollments') {
      setForm({
        student_id: record?.student_id || '',
        course_id: record?.course_id != null ? String(record.course_id) : '',
        semester: record?.semester != null ? String(record.semester) : '202607',
        academic_year: record?.academic_year || '2025/2026',
        status: record?.status || 'ENROLLED',
      });
    } else if (tabId === 'timetables') {
      setForm({
        course_id: record?.course_id != null ? String(record.course_id) : '',
        lecturer_id: record?.lecturer_id || '',
        day_of_week: record?.day_of_week || 'MONDAY',
        start_time: (record?.start_time || '09:00:00').slice(0, 5),
        end_time: (record?.end_time || '11:00:00').slice(0, 5),
        node_id: record?.node_id != null ? String(record.node_id) : '',
        semester: record?.semester != null ? String(record.semester) : '202607',
        academic_year: record?.academic_year || '2025/2026',
      });
    }
    setModal({ open: true, tab: tabId, record });
  };

  const handleSave = async (e) => {
    e.preventDefault();
    const { tab: t, record } = modal;
    const isEdit = Boolean(record);
    setSaving(true);
    try {
      if (t === 'faculties') {
        if (isEdit) {
          await cloudApi.put(`/api/refs/faculties/${encodeURIComponent(record.faculty_id)}`, {
            faculty_name: form.faculty_name.trim(),
            dean_id: form.dean_id,
          });
        } else {
          await cloudApi.post('/api/refs/faculties', {
            faculty_id: form.faculty_id.trim().toUpperCase(),
            faculty_name: form.faculty_name.trim(),
            dean_id: form.dean_id,
          });
        }
      } else if (t === 'departments') {
        if (isEdit) {
          await cloudApi.put(`/api/refs/departments/${encodeURIComponent(record.department_id)}`, {
            department_name: form.department_name.trim(),
            manager_id: form.manager_id,
          });
        } else {
          await cloudApi.post('/api/refs/departments', {
            department_id: form.department_id.trim().toUpperCase(),
            department_name: form.department_name.trim(),
            manager_id: form.manager_id,
          });
        }
      } else if (t === 'programmes') {
        if (isEdit) {
          await cloudApi.put(`/api/refs/programmes/${encodeURIComponent(record.programme_id)}`, {
            programme_name: form.programme_name.trim(),
            faculty_id: form.faculty_id,
            study_level: form.study_level,
            hop_id: form.hop_id,
          });
        } else {
          await cloudApi.post('/api/refs/programmes', {
            programme_id: form.programme_id.trim().toUpperCase(),
            programme_name: form.programme_name.trim(),
            faculty_id: form.faculty_id,
            study_level: form.study_level,
            hop_id: form.hop_id,
          });
        }
      } else if (t === 'courses') {
        const payload = {
          course_code: form.course_code.trim().toUpperCase(),
          course_name: form.course_name.trim(),
          credit_hours: parseInt(form.credit_hours, 10),
          programme_id: form.programme_id,
          course_level: form.course_level,
          is_active: Boolean(form.is_active),
        };
        if (isEdit) {
          await cloudApi.put(`/api/academics/courses/${record.course_id}`, payload);
        } else {
          await cloudApi.post('/api/academics/courses', payload);
        }
      } else if (t === 'enrollments') {
        const payload = {
          student_id: form.student_id,
          course_id: parseInt(form.course_id, 10),
          semester: parseInt(form.semester, 10),
          academic_year: form.academic_year.trim(),
          status: form.status,
        };
        if (isEdit) {
          await cloudApi.put(`/api/academics/enrollments/${record.enrollment_id}`, payload);
        } else {
          await cloudApi.post('/api/academics/enrollments', payload);
        }
      } else if (t === 'timetables') {
        const payload = {
          course_id: parseInt(form.course_id, 10),
          lecturer_id: form.lecturer_id,
          day_of_week: form.day_of_week,
          start_time: form.start_time.length === 5 ? `${form.start_time}:00` : form.start_time,
          end_time: form.end_time.length === 5 ? `${form.end_time}:00` : form.end_time,
          node_id: parseInt(form.node_id, 10),
          semester: parseInt(form.semester, 10),
          academic_year: form.academic_year.trim(),
        };
        if (isEdit) {
          await cloudApi.put(`/api/academics/timetables/${record.timetable_id}`, payload);
        } else {
          await cloudApi.post('/api/academics/timetables', payload);
        }
      }
      toast.success(`${isEdit ? 'Updated' : 'Created'} successfully.`);
      setModal({ open: false, tab: null, record: null });
      invalidate();
    } catch (err) {
      toast.error(err.message || 'Save failed.');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!deleteTarget) return;
    try {
      await cloudApi.delete(deleteTarget.endpoint);
      toast.success('Deleted successfully.');
      invalidate();
    } catch (err) {
      toast.error(err.message || 'Delete failed.');
    } finally {
      setDeleteTarget(null);
    }
  };

  const handleRetryNotification = async (notif) => {
    try {
      await cloudApi.post(`/api/academics/notifications/${notif.notification_id}/retry`, {});
      toast.success('Notification re-queued.');
      invalidate();
    } catch (err) {
      toast.error(err.message || 'Retry failed.');
    }
  };

  const nodeLabel = (nid) => {
    const n = (refs?.nodes || []).find((x) => Number(x.node_id) === Number(nid));
    return n?.room_label || `Node #${nid}`;
  };

  const columns = useMemo(() => {
    const actionCol = (getDeleteCfg) => ({
      id: 'actions',
      header: 'Actions',
      meta: { align: 'right' },
      cell: ({ row }) => (
        <div className="flex justify-end gap-1">
          <button
            type="button"
            onClick={() => openModal(activeTab, row.original)}
            className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <Edit3 className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={() => setDeleteTarget(getDeleteCfg(row.original))}
            className="p-1.5 rounded-lg text-slate-500 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-500/15"
          >
            <Trash2 className="w-4 h-4" />
          </button>
        </div>
      ),
    });

    if (activeTab === 'courses') {
      return [
        { id: 'code', header: 'Code', cell: ({ row }) => <span className="font-mono font-bold text-indigo-600 dark:text-indigo-400">{row.original.course_code}</span> },
        { id: 'name', header: 'Course Name', cell: ({ row }) => <span className="font-semibold">{row.original.course_name}</span> },
        { id: 'prog', header: 'Programme', cell: ({ row }) => <span className="text-xs text-slate-500">{row.original.department || row.original.programme_id}</span> },
        { id: 'credits', header: 'Credits', cell: ({ row }) => <span className="font-mono text-xs">{row.original.credit_hours} cr</span> },
        { id: 'level', header: 'Level', cell: ({ row }) => <StatusBadge variant="neutral">{row.original.course_level}</StatusBadge> },
        {
          id: 'active',
          header: 'Status',
          cell: ({ row }) => (
            <StatusBadge variant={row.original.is_active ? 'success' : 'neutral'} dot>
              {row.original.is_active ? 'Active' : 'Inactive'}
            </StatusBadge>
          ),
        },
        actionCol((r) => ({
          title: 'Delete Course',
          message: `Delete course "${r.course_code} — ${r.course_name}"?`,
          endpoint: `/api/academics/courses/${r.course_id}`,
        })),
      ];
    }
    if (activeTab === 'enrollments') {
      return [
        { id: 'student', header: 'Student ID', cell: ({ row }) => <span className="font-mono font-bold">{row.original.student_id}</span> },
        { id: 'course', header: 'Course', cell: ({ row }) => <span><strong className="font-mono text-indigo-600 dark:text-indigo-400 mr-1.5">{row.original.course_code}</strong>{row.original.course_name}</span> },
        { id: 'term', header: 'Term', cell: ({ row }) => <span className="text-xs text-slate-500">{row.original.academic_year} · Sem {row.original.semester}</span> },
        { id: 'status', header: 'Status', cell: ({ row }) => <StatusBadge variant={row.original.status === 'ENROLLED' ? 'success' : 'info'}>{row.original.status}</StatusBadge> },
        actionCol((r) => ({
          title: 'Delete Enrollment',
          message: `Remove ${r.student_id} from ${r.course_code || `Course #${r.course_id}`} (${r.semester})?`,
          endpoint: `/api/academics/enrollments/${r.enrollment_id}`,
        })),
      ];
    }
    if (activeTab === 'timetables') {
      return [
        { id: 'course', header: 'Course', cell: ({ row }) => <span className="font-mono font-bold">{row.original.course_code || `Course #${row.original.course_id}`}</span> },
        { id: 'day', header: 'Day & Time', cell: ({ row }) => <span className="text-xs font-mono">{row.original.day_of_week} · {row.original.start_time}–{row.original.end_time}</span> },
        { id: 'lec', header: 'Lecturer', cell: ({ row }) => <span className="font-mono text-xs">{row.original.lecturer_id}</span> },
        { id: 'room', header: 'Room', cell: ({ row }) => <span className="text-xs text-slate-600 dark:text-slate-300">{nodeLabel(row.original.node_id)}</span> },
        { id: 'term', header: 'Term', cell: ({ row }) => <span className="text-xs text-slate-500">{row.original.academic_year} · {row.original.semester}</span> },
        actionCol((r) => ({
          title: 'Delete Timetable Slot',
          message: `Delete timetable slot #${r.timetable_id}?`,
          endpoint: `/api/academics/timetables/${r.timetable_id}`,
        })),
      ];
    }
    if (activeTab === 'notifications') {
      return [
        {
          id: 'title',
          header: 'Notification',
          cell: ({ row }) => (
            <div>
              <div className="font-semibold text-slate-900 dark:text-slate-100">{row.original.title}</div>
              <div className="text-xs text-slate-500 max-w-md truncate">{row.original.body}</div>
              {row.original.delivery_error && (
                <div className="text-[11px] text-red-600 mt-0.5 truncate max-w-md">{row.original.delivery_error}</div>
              )}
            </div>
          ),
        },
        {
          id: 'meta',
          header: 'Event / Recipient',
          cell: ({ row }) => (
            <div className="text-xs space-y-0.5">
              <div className="font-mono text-slate-600 dark:text-slate-300">{row.original.event_type || 'GENERAL'}</div>
              <div className="text-slate-500">
                {row.original.recipient_user_id ? `User #${row.original.recipient_user_id}` : 'System'} · {row.original.attempt_count ?? 0} attempt(s)
              </div>
            </div>
          ),
        },
        {
          id: 'status',
          header: 'Delivery',
          cell: ({ row }) => (
            <StatusBadge variant={row.original.status === 'SENT' ? 'success' : row.original.status === 'FAILED' ? 'danger' : 'neutral'}>
              {row.original.status}
            </StatusBadge>
          ),
        },
        {
          id: 'time',
          header: 'Created / Sent',
          cell: ({ row }) => (
            <div className="text-xs text-slate-500 tabular-nums">
              <div>{formatDateTime(row.original.created_at)}</div>
              {row.original.sent_at && <div className="text-[10px]">Sent {formatDateTime(row.original.sent_at)}</div>}
            </div>
          ),
        },
        {
          id: 'actions',
          header: 'Actions',
          meta: { align: 'right' },
          cell: ({ row }) => (
            <div className="flex justify-end gap-1">
              {row.original.status !== 'SENT' && (
                <button
                  type="button"
                  onClick={() => handleRetryNotification(row.original)}
                  title="Retry notification delivery"
                  className="p-1.5 rounded-lg text-indigo-600 hover:bg-indigo-50 dark:hover:bg-indigo-500/15"
                >
                  <RotateCw className="w-4 h-4" />
                </button>
              )}
              <button
                type="button"
                onClick={() =>
                  setDeleteTarget({
                    title: 'Delete Notification',
                    message: `Delete notification #${row.original.notification_id}?`,
                    endpoint: `/api/academics/notifications/${row.original.notification_id}`,
                  })
                }
                className="p-1.5 rounded-lg text-slate-500 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-500/15"
              >
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
          ),
        },
      ];
    }
    if (activeTab === 'faculties') {
      return [
        { id: 'id', header: 'Faculty ID', cell: ({ row }) => <span className="font-mono font-bold text-xs">{row.original.faculty_id}</span> },
        { id: 'name', header: 'Faculty Name', cell: ({ row }) => <span className="font-semibold">{row.original.faculty_name}</span> },
        { id: 'dean', header: 'Dean ID', cell: ({ row }) => <span className="font-mono text-xs text-slate-500">{row.original.dean_id}</span> },
        actionCol((r) => ({
          title: 'Delete Faculty',
          message: `Delete faculty "${r.faculty_name}" (${r.faculty_id})?`,
          endpoint: `/api/refs/faculties/${encodeURIComponent(r.faculty_id)}`,
        })),
      ];
    }
    if (activeTab === 'departments') {
      return [
        { id: 'id', header: 'Department ID', cell: ({ row }) => <span className="font-mono font-bold text-xs">{row.original.department_id}</span> },
        { id: 'name', header: 'Department Name', cell: ({ row }) => <span className="font-semibold">{row.original.department_name}</span> },
        { id: 'mgr', header: 'Manager ID', cell: ({ row }) => <span className="font-mono text-xs text-slate-500">{row.original.manager_id}</span> },
        actionCol((r) => ({
          title: 'Delete Department',
          message: `Delete department "${r.department_name}" (${r.department_id})?`,
          endpoint: `/api/refs/departments/${encodeURIComponent(r.department_id)}`,
        })),
      ];
    }
    return [
      { id: 'id', header: 'Programme ID', cell: ({ row }) => <span className="font-mono font-bold text-xs">{row.original.programme_id}</span> },
      { id: 'name', header: 'Programme Name', cell: ({ row }) => <span className="font-semibold">{row.original.programme_name}</span> },
      { id: 'level', header: 'Study Level', cell: ({ row }) => <StatusBadge variant="info">{row.original.study_level || 'DEGREE'}</StatusBadge> },
      { id: 'fac', header: 'Faculty ID', cell: ({ row }) => <span className="font-mono text-xs text-slate-500">{row.original.faculty_id}</span> },
      { id: 'hop', header: 'Head (HoP)', cell: ({ row }) => <span className="font-mono text-xs text-slate-500">{row.original.hop_id}</span> },
      actionCol((r) => ({
        title: 'Delete Programme',
        message: `Delete programme "${r.programme_name}" (${r.programme_id})?`,
        endpoint: `/api/refs/programmes/${encodeURIComponent(r.programme_id)}`,
      })),
    ];
  }, [activeTab, refs]);

  const addButtonLabel = {
    courses: 'Add Course',
    enrollments: 'Add Enrollment',
    timetables: 'Add Timetable Slot',
    faculties: 'Add Faculty',
    departments: 'Add Department',
    programmes: 'Add Programme',
  }[activeTab];

  return (
    <div className="space-y-5">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-extrabold text-slate-900 dark:text-slate-100 tracking-tight">
            Academics & Organizational Structure
          </h1>
          <p className="text-xs text-slate-500 mt-0.5">
            Manage faculties, departments, programmes (with study level), courses, student enrollments, timetables, and notification delivery.
          </p>
        </div>
        {addButtonLabel && (
          <button
            type="button"
            onClick={() => openModal(activeTab, null)}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white self-start sm:self-auto"
          >
            <Plus className="w-4 h-4" /> {addButtonLabel}
          </button>
        )}
      </div>

      <div className="flex flex-wrap gap-1.5 border-b border-slate-200 dark:border-slate-800 pb-3">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            onClick={() => setTab(t.id)}
            className={`px-3.5 py-1.5 rounded-xl text-xs font-bold transition-colors ${
              activeTab === t.id
                ? 'bg-indigo-600 text-white'
                : 'bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 text-slate-600 dark:text-slate-400 hover:text-slate-900'
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-3.5">
        <div className="relative max-w-xs">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder={`Search ${activeTab}...`}
            className="w-full pl-9 pr-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-sm"
          />
        </div>
      </div>

      <DataTable
        columns={columns}
        data={rows}
        loading={isLoading}
        total={isPaginated ? (data?.total ?? 0) : rows.length}
        page={isPaginated ? (data?.page ?? page) : 1}
        pageSize={isPaginated ? (data?.page_size ?? pageSize) : Math.max(rows.length, 25)}
        totalPages={isPaginated ? (data?.total_pages ?? 1) : 1}
        onPageChange={
          isPaginated
            ? (p) => {
                const next = new URLSearchParams(searchParams);
                next.set('page', String(p));
                setSearchParams(next, { replace: true });
              }
            : undefined
        }
        onPageSizeChange={
          isPaginated
            ? (sz) => {
                const next = new URLSearchParams(searchParams);
                next.set('page_size', String(sz));
                next.set('page', '1');
                setSearchParams(next, { replace: true });
              }
            : undefined
        }
      />

      {modal.open && (
        <div
          className="fixed inset-0 z-[85] flex items-center justify-center bg-slate-900/50 p-4"
          onClick={() => setModal({ open: false, tab: null, record: null })}
        >
          <div
            className="w-full max-w-lg rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <h3 className="text-base font-bold text-slate-900 dark:text-slate-100">
                {modal.record ? 'Edit' : 'Create'}{' '}
                {{
                  faculties: 'Faculty',
                  departments: 'Department',
                  programmes: 'Programme',
                  courses: 'Course',
                  enrollments: 'Course Enrollment',
                  timetables: 'Timetable Slot',
                }[modal.tab]}
              </h3>
              <button
                type="button"
                onClick={() => setModal({ open: false, tab: null, record: null })}
                className="p-1 text-slate-400"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <form onSubmit={handleSave} className="space-y-4">
              {modal.tab === 'faculties' && (
                <>
                  <div>
                    <label className={labelCls}>Faculty ID *</label>
                    <input
                      type="text"
                      required
                      disabled={Boolean(modal.record)}
                      placeholder="e.g. FAC-FCI"
                      value={form.faculty_id || ''}
                      onChange={(e) => setForm((f) => ({ ...f, faculty_id: e.target.value }))}
                      className={`${inputCls} disabled:opacity-60`}
                    />
                  </div>
                  <div>
                    <label className={labelCls}>Faculty Name *</label>
                    <input
                      type="text"
                      required
                      value={form.faculty_name || ''}
                      onChange={(e) => setForm((f) => ({ ...f, faculty_name: e.target.value }))}
                      className={inputCls}
                    />
                  </div>
                  <div>
                    <label className={labelCls}>Dean (Staff Member) *</label>
                    <select
                      required
                      value={form.dean_id || ''}
                      onChange={(e) => setForm((f) => ({ ...f, dean_id: e.target.value }))}
                      className={inputCls}
                    >
                      <option value="">Select staff...</option>
                      {(refs?.staff || []).map((s) => (
                        <option key={s.staff_id} value={s.staff_id}>
                          {s.staff_id} — {s.user?.full_name || s.position}
                        </option>
                      ))}
                    </select>
                  </div>
                </>
              )}

              {modal.tab === 'departments' && (
                <>
                  <div>
                    <label className={labelCls}>Department ID *</label>
                    <input
                      type="text"
                      required
                      disabled={Boolean(modal.record)}
                      placeholder="e.g. DEP-IT"
                      value={form.department_id || ''}
                      onChange={(e) => setForm((f) => ({ ...f, department_id: e.target.value }))}
                      className={`${inputCls} disabled:opacity-60`}
                    />
                  </div>
                  <div>
                    <label className={labelCls}>Department Name *</label>
                    <input
                      type="text"
                      required
                      value={form.department_name || ''}
                      onChange={(e) => setForm((f) => ({ ...f, department_name: e.target.value }))}
                      className={inputCls}
                    />
                  </div>
                  <div>
                    <label className={labelCls}>Department Manager (Staff) *</label>
                    <select
                      required
                      value={form.manager_id || ''}
                      onChange={(e) => setForm((f) => ({ ...f, manager_id: e.target.value }))}
                      className={inputCls}
                    >
                      <option value="">Select staff...</option>
                      {(refs?.staff || []).map((s) => (
                        <option key={s.staff_id} value={s.staff_id}>
                          {s.staff_id} — {s.user?.full_name || s.position}
                        </option>
                      ))}
                    </select>
                  </div>
                </>
              )}

              {modal.tab === 'programmes' && (
                <>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                      <label className={labelCls}>Programme ID *</label>
                      <input
                        type="text"
                        required
                        disabled={Boolean(modal.record)}
                        placeholder="e.g. PRG-CS"
                        value={form.programme_id || ''}
                        onChange={(e) => setForm((f) => ({ ...f, programme_id: e.target.value }))}
                        className={`${inputCls} disabled:opacity-60`}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>Study Level *</label>
                      <select
                        value={form.study_level || 'DEGREE'}
                        onChange={(e) => setForm((f) => ({ ...f, study_level: e.target.value }))}
                        className={inputCls}
                      >
                        {STUDY_LEVELS.map((lvl) => (
                          <option key={lvl} value={lvl}>
                            {lvl}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                  <div>
                    <label className={labelCls}>Programme Name *</label>
                    <input
                      type="text"
                      required
                      value={form.programme_name || ''}
                      onChange={(e) => setForm((f) => ({ ...f, programme_name: e.target.value }))}
                      className={inputCls}
                    />
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                      <label className={labelCls}>Faculty *</label>
                      <select
                        required
                        value={form.faculty_id || ''}
                        onChange={(e) => setForm((f) => ({ ...f, faculty_id: e.target.value }))}
                        className={inputCls}
                      >
                        <option value="">Select faculty...</option>
                        {(refs?.faculties || []).map((f) => (
                          <option key={f.faculty_id} value={f.faculty_id}>
                            {f.faculty_name}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className={labelCls}>Head of Programme (HoP) *</label>
                      <select
                        required
                        value={form.hop_id || ''}
                        onChange={(e) => setForm((f) => ({ ...f, hop_id: e.target.value }))}
                        className={inputCls}
                      >
                        <option value="">Select staff...</option>
                        {(refs?.staff || []).map((s) => (
                          <option key={s.staff_id} value={s.staff_id}>
                            {s.staff_id} — {s.user?.full_name || s.position}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                </>
              )}

              {modal.tab === 'courses' && (
                <>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                      <label className={labelCls}>Course Code *</label>
                      <input
                        type="text"
                        required
                        placeholder="e.g. CSC301"
                        value={form.course_code || ''}
                        onChange={(e) => setForm((f) => ({ ...f, course_code: e.target.value }))}
                        className={inputCls}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>Credit Hours *</label>
                      <input
                        type="number"
                        required
                        min={1}
                        max={12}
                        value={form.credit_hours ?? 3}
                        onChange={(e) => setForm((f) => ({ ...f, credit_hours: e.target.value }))}
                        className={inputCls}
                      />
                    </div>
                  </div>
                  <div>
                    <label className={labelCls}>Course Name *</label>
                    <input
                      type="text"
                      required
                      value={form.course_name || ''}
                      onChange={(e) => setForm((f) => ({ ...f, course_name: e.target.value }))}
                      className={inputCls}
                    />
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                      <label className={labelCls}>Programme *</label>
                      <select
                        required
                        value={form.programme_id || ''}
                        onChange={(e) => setForm((f) => ({ ...f, programme_id: e.target.value }))}
                        className={inputCls}
                      >
                        <option value="">Select programme...</option>
                        {(refs?.programmes || []).map((p) => (
                          <option key={p.programme_id} value={p.programme_id}>
                            {p.programme_name}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className={labelCls}>Course Level *</label>
                      <select
                        value={form.course_level || 'UNDERGRADUATE'}
                        onChange={(e) => setForm((f) => ({ ...f, course_level: e.target.value }))}
                        className={inputCls}
                      >
                        {COURSE_LEVELS.map((lvl) => (
                          <option key={lvl} value={lvl}>
                            {lvl}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                  <label className="flex items-center gap-2 text-xs font-semibold text-slate-700 dark:text-slate-300">
                    <input
                      type="checkbox"
                      checked={Boolean(form.is_active)}
                      onChange={(e) => setForm((f) => ({ ...f, is_active: e.target.checked }))}
                      className="w-4 h-4 rounded text-indigo-600"
                    />
                    Course is active for enrollments
                  </label>
                </>
              )}

              {modal.tab === 'enrollments' && (
                <>
                  <div>
                    <label className={labelCls}>Student *</label>
                    <select
                      required
                      value={form.student_id || ''}
                      onChange={(e) => setForm((f) => ({ ...f, student_id: e.target.value }))}
                      className={inputCls}
                    >
                      <option value="">Select student...</option>
                      {(studentsRef || []).map((s) => (
                        <option key={s.student_id} value={s.student_id}>
                          {s.student_id} — {s.user?.full_name || ''} ({s.enrollment_status})
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className={labelCls}>Course *</label>
                    <select
                      required
                      value={form.course_id || ''}
                      onChange={(e) => setForm((f) => ({ ...f, course_id: e.target.value }))}
                      className={inputCls}
                    >
                      <option value="">Select course...</option>
                      {(refs?.courses || []).map((c) => (
                        <option key={c.course_id} value={String(c.course_id)}>
                          {c.course_code} — {c.course_name}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                    <div>
                      <label className={labelCls}>Semester *</label>
                      <input
                        type="text"
                        required
                        maxLength={6}
                        pattern="\d{6}"
                        value={form.semester || ''}
                        onChange={(e) => setForm((f) => ({ ...f, semester: e.target.value.replace(/\D/g, '').slice(0, 6) }))}
                        className={inputCls}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>Academic Year *</label>
                      <input
                        type="text"
                        required
                        placeholder="2025/2026"
                        value={form.academic_year || ''}
                        onChange={(e) => setForm((f) => ({ ...f, academic_year: e.target.value }))}
                        className={inputCls}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>Status *</label>
                      <select
                        value={form.status || 'ENROLLED'}
                        onChange={(e) => setForm((f) => ({ ...f, status: e.target.value }))}
                        className={inputCls}
                      >
                        {ENROLLMENT_STATUSES.map((st) => (
                          <option key={st} value={st}>
                            {st}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                </>
              )}

              {modal.tab === 'timetables' && (
                <>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                      <label className={labelCls}>Course *</label>
                      <select
                        required
                        value={form.course_id || ''}
                        onChange={(e) => setForm((f) => ({ ...f, course_id: e.target.value }))}
                        className={inputCls}
                      >
                        <option value="">Select course...</option>
                        {(refs?.courses || []).map((c) => (
                          <option key={c.course_id} value={String(c.course_id)}>
                            {c.course_code} — {c.course_name}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className={labelCls}>Lecturer *</label>
                      <select
                        required
                        value={form.lecturer_id || ''}
                        onChange={(e) => setForm((f) => ({ ...f, lecturer_id: e.target.value }))}
                        className={inputCls}
                      >
                        <option value="">Select lecturer...</option>
                        {(refs?.lecturers || []).map((l) => (
                          <option key={l.lecturer_id} value={l.lecturer_id}>
                            {l.lecturer_id} — {l.user?.full_name || l.position}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                    <div>
                      <label className={labelCls}>Day *</label>
                      <select
                        value={form.day_of_week || 'MONDAY'}
                        onChange={(e) => setForm((f) => ({ ...f, day_of_week: e.target.value }))}
                        className={inputCls}
                      >
                        {DAYS_OF_WEEK.map((d) => (
                          <option key={d} value={d}>
                            {d}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className={labelCls}>Start Time *</label>
                      <input
                        type="time"
                        required
                        value={form.start_time || ''}
                        onChange={(e) => setForm((f) => ({ ...f, start_time: e.target.value }))}
                        className={inputCls}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>End Time *</label>
                      <input
                        type="time"
                        required
                        value={form.end_time || ''}
                        onChange={(e) => setForm((f) => ({ ...f, end_time: e.target.value }))}
                        className={inputCls}
                      />
                    </div>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                    <div>
                      <label className={labelCls}>Room / Node *</label>
                      <select
                        required
                        value={form.node_id || ''}
                        onChange={(e) => setForm((f) => ({ ...f, node_id: e.target.value }))}
                        className={inputCls}
                      >
                        <option value="">Select room...</option>
                        {(refs?.nodes || []).map((n) => (
                          <option key={n.node_id} value={String(n.node_id)}>
                            {n.room_label || `Node #${n.node_id}`}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className={labelCls}>Semester *</label>
                      <input
                        type="text"
                        required
                        maxLength={6}
                        pattern="\d{6}"
                        value={form.semester || ''}
                        onChange={(e) => setForm((f) => ({ ...f, semester: e.target.value.replace(/\D/g, '').slice(0, 6) }))}
                        className={inputCls}
                      />
                    </div>
                    <div>
                      <label className={labelCls}>Academic Year *</label>
                      <input
                        type="text"
                        required
                        value={form.academic_year || ''}
                        onChange={(e) => setForm((f) => ({ ...f, academic_year: e.target.value }))}
                        className={inputCls}
                      />
                    </div>
                  </div>
                </>
              )}

              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setModal({ open: false, tab: null, record: null })}
                  className="px-4 py-2 rounded-xl text-sm font-semibold bg-slate-100 dark:bg-slate-800"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={saving}
                  className="px-4 py-2 rounded-xl text-sm font-bold bg-indigo-600 text-white disabled:opacity-50"
                >
                  {saving ? 'Saving...' : 'Save'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title={deleteTarget?.title || 'Delete Record'}
        message={deleteTarget?.message || 'Delete this record?'}
        confirmLabel="Delete"
        onConfirm={handleDelete}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  );
}
