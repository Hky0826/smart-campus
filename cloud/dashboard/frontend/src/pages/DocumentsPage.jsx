import { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, Edit3, Eye, FileText, Plus, Search, Trash2, Upload, X } from 'lucide-react';
import { cloudApi, formatDateTime } from '../lib/cloudApi';
import { useToast } from '../providers/ToastProvider';
import { DataTable } from '../components/ui/DataTable';
import { StatusBadge } from '../components/ui/StatusBadge';
import { ConfirmDialog } from '../components/ui/ConfirmDialog';

const FALLBACK_ROLES = ['VISITOR', 'STUDENT', 'LECTURER', 'STAFF', 'ADMIN'];
const CATEGORIES = [
  'GENERAL',
  'ACADEMIC',
  'ADMISSIONS',
  'FEES_SCHOLARSHIPS',
  'FACILITIES',
  'POLICIES',
  'STUDENT_LIFE',
  'RESEARCH',
  'INTERNATIONAL',
];
const TARGET_AUDIENCES = ['ALL', 'UNDERGRADUATE', 'POSTGRADUATE', 'INTERNATIONAL', 'STAFF', 'STUDENT'];

const inputCls =
  'w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm';
const labelCls = 'block text-xs font-bold uppercase text-slate-500 mb-1';

export function DocumentsPage() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [search, setSearch] = useState('');
  const [modal, setModal] = useState({ open: false, doc: null });
  const [title, setTitle] = useState('');
  const [file, setFile] = useState(null);
  const [allowedRoles, setAllowedRoles] = useState(['VISITOR']);
  const [category, setCategory] = useState('GENERAL');
  const [facultyCode, setFacultyCode] = useState('');
  const [targetAudience, setTargetAudience] = useState('ALL');
  const [validityYear, setValidityYear] = useState('');
  const [isActive, setIsActive] = useState(true);
  const [saving, setSaving] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState(null);
  const [chunksDoc, setChunksDoc] = useState(null);

  const { data: docs = [], isLoading } = useQuery({
    queryKey: ['rag-documents'],
    queryFn: () => cloudApi.get('/api/rag/documents'),
  });

  const { data: rolesRes } = useQuery({
    queryKey: ['roles'],
    queryFn: () => cloudApi.get('/api/iam/roles'),
    staleTime: 60_000,
  });

  const { data: chunks = [], isLoading: loadingChunks } = useQuery({
    queryKey: ['rag-doc-chunks', chunksDoc?.document_id],
    queryFn: () => cloudApi.get(`/api/rag/documents/${chunksDoc.document_id}/chunks`),
    enabled: Boolean(chunksDoc),
  });

  const availableRoles = useMemo(() => {
    const names = (rolesRes || []).map((r) => String(r.role_name).toUpperCase());
    return names.length ? names : FALLBACK_ROLES;
  }, [rolesRes]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return docs;
    return docs.filter(
      (d) =>
        d.title?.toLowerCase().includes(q) ||
        d.filename?.toLowerCase().includes(q) ||
        d.category?.toLowerCase().includes(q)
    );
  }, [docs, search]);

  const openModal = (doc = null) => {
    setTitle(doc?.title || '');
    setFile(null);
    setAllowedRoles(doc?.allowed_roles?.length ? doc.allowed_roles : [doc?.access_level || 'VISITOR']);
    setCategory(doc?.category || 'GENERAL');
    setFacultyCode(doc?.faculty_code || '');
    setTargetAudience(doc?.target_audience || 'ALL');
    setValidityYear(doc?.validity_year != null ? String(doc.validity_year) : '');
    setIsActive(doc ? Boolean(doc.is_active) : true);
    setModal({ open: true, doc });
  };

  const toggleRole = (role) => {
    setAllowedRoles((prev) =>
      prev.includes(role) ? prev.filter((r) => r !== role) : [...prev, role]
    );
  };

  const handleSave = async (e) => {
    e.preventDefault();
    const isEdit = Boolean(modal.doc);
    if (!title.trim() || (!isEdit && !file)) return;
    setSaving(true);
    try {
      const rolesToSave = allowedRoles.length ? allowedRoles : ['VISITOR'];
      const fd = new FormData();
      fd.append('title', title.trim());
      fd.append('uploaded_by', '1');
      fd.append('allowed_roles', JSON.stringify(rolesToSave));
      fd.append('access_level', rolesToSave[0] || 'VISITOR');
      fd.append('category', category);
      fd.append('faculty_code', facultyCode.trim());
      fd.append('target_audience', targetAudience);
      if (validityYear.trim()) fd.append('validity_year', validityYear.trim());
      fd.append('is_active', String(Boolean(isActive)));
      if (file) fd.append('file', file);

      if (isEdit) {
        await cloudApi.put(`/api/rag/documents/${modal.doc.document_id}`, fd);
        toast.success('Document metadata updated.');
      } else {
        await cloudApi.post('/api/rag/documents', fd);
        toast.success('Document uploaded and queued for indexing.');
      }
      setModal({ open: false, doc: null });
      queryClient.invalidateQueries({ queryKey: ['rag-documents'] });
    } catch (err) {
      toast.error(err.message);
    } finally {
      setSaving(false);
    }
  };

  const handleToggleActive = async (doc) => {
    try {
      await cloudApi.post(`/api/rag/documents/${doc.document_id}/toggle-active`, {});
      toast.success('Document status updated.');
      queryClient.invalidateQueries({ queryKey: ['rag-documents'] });
    } catch (err) {
      toast.error(err.message);
    }
  };

  const handleDelete = async () => {
    if (!deleteTarget) return;
    try {
      await cloudApi.delete(`/api/rag/documents/${deleteTarget.document_id}`);
      toast.success('Document deleted.');
      queryClient.invalidateQueries({ queryKey: ['rag-documents'] });
    } catch (err) {
      toast.error(err.message);
    } finally {
      setDeleteTarget(null);
    }
  };

  const columns = useMemo(
    () => [
      {
        id: 'doc',
        header: 'Document',
        cell: ({ row }) => (
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-xl bg-indigo-50 dark:bg-indigo-500/15 text-indigo-600 dark:text-indigo-400 flex items-center justify-center shrink-0">
              <FileText className="w-4 h-4" />
            </div>
            <div>
              <div className="font-bold text-slate-900 dark:text-slate-100">{row.original.title}</div>
              <div className="text-xs font-mono text-slate-500">{row.original.filename}</div>
            </div>
          </div>
        ),
      },
      {
        id: 'meta',
        header: 'Metadata',
        cell: ({ row }) => (
          <div className="flex flex-wrap gap-1">
            <StatusBadge variant="neutral">{row.original.category || 'GENERAL'}</StatusBadge>
            <StatusBadge variant="neutral">{row.original.target_audience || 'ALL'}</StatusBadge>
            {row.original.faculty_code && <StatusBadge variant="info">{row.original.faculty_code}</StatusBadge>}
            {row.original.validity_year && <StatusBadge variant="neutral">{row.original.validity_year}</StatusBadge>}
          </div>
        ),
      },
      {
        id: 'access',
        header: 'Allowed Roles',
        cell: ({ row }) => {
          const roles = row.original.allowed_roles?.length ? row.original.allowed_roles : [row.original.access_level || 'PUBLIC'];
          return (
            <div className="flex flex-wrap gap-1">
              {roles.map((r) => (
                <StatusBadge key={r} variant="info">{r}</StatusBadge>
              ))}
            </div>
          );
        },
      },
      {
        id: 'indexing',
        header: 'Indexing & Status',
        cell: ({ row }) => (
          <div className="flex items-center gap-1.5 flex-wrap">
            <StatusBadge
              variant={
                row.original.chunking_status === 'COMPLETED'
                  ? 'success'
                  : row.original.chunking_status === 'FAILED'
                  ? 'danger'
                  : 'warning'
              }
            >
              {row.original.chunking_status || 'PENDING'}
            </StatusBadge>
            <button type="button" onClick={() => handleToggleActive(row.original)}>
              <StatusBadge variant={row.original.is_active ? 'success' : 'neutral'} dot>
                {row.original.is_active ? 'Active' : 'Archived'}
              </StatusBadge>
            </button>
          </div>
        ),
      },
      {
        id: 'uploaded',
        header: 'Uploaded',
        cell: ({ row }) => (
          <span className="text-xs text-slate-500 tabular-nums">
            {formatDateTime(row.original.uploaded_at || row.original.created_at)}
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
              onClick={() => setChunksDoc(row.original)}
              title="Inspect indexed chunks"
              className="p-1.5 rounded-lg text-slate-500 hover:text-indigo-600 hover:bg-indigo-50 dark:hover:bg-indigo-500/15"
            >
              <Eye className="w-4 h-4" />
            </button>
            <a
              href={`/api/rag/documents/${row.original.document_id}/download`}
              target="_blank"
              rel="noreferrer"
              title="Download original file"
              className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              <Download className="w-4 h-4" />
            </a>
            <button
              type="button"
              onClick={() => openModal(row.original)}
              title="Edit metadata"
              className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              <Edit3 className="w-4 h-4" />
            </button>
            <button
              type="button"
              onClick={() => setDeleteTarget(row.original)}
              className="p-1.5 rounded-lg text-slate-500 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-500/15"
              title="Delete Document"
            >
              <Trash2 className="w-4 h-4" />
            </button>
          </div>
        ),
      },
    ],
    []
  );

  return (
    <div className="space-y-5">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-extrabold text-slate-900 dark:text-slate-100 tracking-tight">
            Knowledge Base Documents
          </h1>
        </div>
        <button
          type="button"
          onClick={() => openModal(null)}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white"
        >
          <Plus className="w-4 h-4" /> Upload Document
        </button>
      </div>

      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-3.5">
        <div className="relative max-w-xs">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter documents..."
            className="w-full pl-9 pr-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-sm"
          />
        </div>
      </div>

      <DataTable columns={columns} data={filtered} loading={isLoading} total={filtered.length} />

      {modal.open && (
        <div className="fixed inset-0 z-[85] flex items-center justify-center bg-slate-900/50 p-4" onClick={() => setModal({ open: false, doc: null })}>
          <div className="w-full max-w-xl max-h-[90vh] overflow-y-auto rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-base font-bold">{modal.doc ? 'Edit Knowledge Document' : 'Upload Knowledge Document'}</h3>
              <button type="button" onClick={() => setModal({ open: false, doc: null })} className="p-1 text-slate-400"><X className="w-4 h-4" /></button>
            </div>
            <form onSubmit={handleSave} className="space-y-4">
              <div>
                <label className={labelCls}>Title *</label>
                <input type="text" required value={title} onChange={(e) => setTitle(e.target.value)} className={inputCls} />
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label className={labelCls}>Category</label>
                  <select value={category} onChange={(e) => setCategory(e.target.value)} className={inputCls}>
                    {CATEGORIES.map((c) => (
                      <option key={c} value={c}>{c}</option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className={labelCls}>Target Audience</label>
                  <select value={targetAudience} onChange={(e) => setTargetAudience(e.target.value)} className={inputCls}>
                    {TARGET_AUDIENCES.map((a) => (
                      <option key={a} value={a}>{a}</option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className={labelCls}>Faculty Code (Optional)</label>
                  <input type="text" placeholder="e.g. FAC-FCI" value={facultyCode} onChange={(e) => setFacultyCode(e.target.value)} className={inputCls} />
                </div>
                <div>
                  <label className={labelCls}>Validity Year (Optional)</label>
                  <input type="number" min={2000} max={2100} placeholder="e.g. 2026" value={validityYear} onChange={(e) => setValidityYear(e.target.value)} className={inputCls} />
                </div>
              </div>

              <div>
                <label className={labelCls}>
                  File (PDF, DOCX, TXT, MD, CSV) {modal.doc ? '(Optional replacement)' : '*'}
                </label>
                <label className="flex items-center justify-center gap-2 border-2 border-dashed border-slate-300 dark:border-slate-700 rounded-xl p-4 cursor-pointer text-xs font-semibold text-slate-600 dark:text-slate-300">
                  <Upload className="w-4 h-4" />
                  <span>{file ? file.name : modal.doc?.filename ? `Current: ${modal.doc.filename} (click to replace)` : 'Choose document file'}</span>
                  <input type="file" required={!modal.doc} accept=".pdf,.docx,.doc,.txt,.md,.csv" className="hidden" onChange={(e) => setFile(e.target.files?.[0] || null)} />
                </label>
              </div>

              <div>
                <label className={labelCls}>Allowed Roles</label>
                <div className="flex flex-wrap gap-2">
                  {availableRoles.map((r) => (
                    <button
                      key={r}
                      type="button"
                      onClick={() => toggleRole(r)}
                      className={`px-3 py-1.5 rounded-lg text-xs font-bold border transition-colors ${
                        allowedRoles.includes(r)
                          ? 'bg-indigo-600 text-white border-indigo-600'
                          : 'bg-slate-50 dark:bg-slate-950 text-slate-600 dark:text-slate-400 border-slate-200 dark:border-slate-800'
                      }`}
                    >
                      {r}
                    </button>
                  ))}
                </div>
              </div>

              <label className="flex items-center gap-2 text-xs font-semibold text-slate-700 dark:text-slate-300">
                <input
                  type="checkbox"
                  checked={isActive}
                  onChange={(e) => setIsActive(e.target.checked)}
                  className="w-4 h-4 rounded text-indigo-600"
                />
                Document active in RAG knowledge base
              </label>

              <div className="flex justify-end gap-2 pt-2">
                <button type="button" onClick={() => setModal({ open: false, doc: null })} className="px-4 py-2 rounded-xl text-sm font-semibold bg-slate-100 dark:bg-slate-800">Cancel</button>
                <button type="submit" disabled={saving} className="px-4 py-2 rounded-xl text-sm font-bold bg-indigo-600 text-white">
                  {saving ? 'Saving...' : modal.doc ? 'Save Changes' : 'Upload'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {chunksDoc && (
        <div className="fixed inset-0 z-[88] flex justify-end bg-slate-900/50" onClick={() => setChunksDoc(null)}>
          <div className="w-full max-w-2xl h-full bg-white dark:bg-slate-900 border-l border-slate-200 dark:border-slate-800 shadow-2xl flex flex-col" onClick={(e) => e.stopPropagation()}>
            <div className="p-5 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
              <div>
                <h3 className="text-base font-bold text-slate-900 dark:text-slate-100">Indexed Chunks — {chunksDoc.title}</h3>
                <p className="text-xs text-slate-500 mt-0.5">{chunks.length} chunk(s) · Status: {chunksDoc.chunking_status}</p>
              </div>
              <button type="button" onClick={() => setChunksDoc(null)} className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto p-5 space-y-3">
              {loadingChunks ? (
                <p className="text-xs text-slate-500">Loading document chunks...</p>
              ) : chunks.length === 0 ? (
                <p className="text-xs text-slate-500">No indexed chunks available for this document yet.</p>
              ) : (
                chunks.map((c) => (
                  <div key={c.chunk_id} className="p-3.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/50 space-y-1.5">
                    <div className="flex items-center justify-between gap-2 text-[11px]">
                      <span className="font-mono font-bold text-indigo-600 dark:text-indigo-400">
                        Chunk #{c.chunk_index} · {c.chunk_type}
                      </span>
                      <span className="text-slate-400">{c.char_count ?? c.chunk_text?.length ?? 0} chars</span>
                    </div>
                    {c.section_path && <div className="text-[11px] font-mono text-slate-500">{c.section_path}</div>}
                    <p className="text-xs text-slate-700 dark:text-slate-300 whitespace-pre-wrap">{c.chunk_text}</p>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="Delete Document"
        message={`Remove "${deleteTarget?.title}" and its indexed vector chunks?`}
        confirmLabel="Delete"
        onConfirm={handleDelete}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  );
}
