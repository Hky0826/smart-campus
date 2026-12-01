import { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Edit3, Plus, Trash2, X } from 'lucide-react';
import { cloudApi } from '../lib/cloudApi';
import { useToast } from '../providers/ToastProvider';
import { DataTable } from '../components/ui/DataTable';
import { StatusBadge } from '../components/ui/StatusBadge';
import { ConfirmDialog } from '../components/ui/ConfirmDialog';

export function SpeechConfigPage() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [subTab, setSubTab] = useState('phrases');

  // Add phrase form
  const [phrase, setPhrase] = useState('');
  const [category, setCategory] = useState('CAMPUS');
  const [description, setDescription] = useState('');

  // Edit phrase modal
  const [editPhrase, setEditPhrase] = useState(null);
  const [editPhraseText, setEditPhraseText] = useState('');
  const [editCategory, setEditCategory] = useState('GENERAL');
  const [editDesc, setEditDesc] = useState('');
  const [savingPhrase, setSavingPhrase] = useState(false);

  // Add language form & delete target
  const [langCode, setLangCode] = useState('');
  const [langName, setLangName] = useState('');
  const [langDefault, setLangDefault] = useState(false);
  const [deleteLangTarget, setDeleteLangTarget] = useState(null);

  const { data: phrases = [], isLoading: loadingPhrases } = useQuery({
    queryKey: ['adaptation-phrases'],
    queryFn: () => cloudApi.get('/api/rag/adaptation-phrases'),
  });

  const { data: languages = [], isLoading: loadingLangs } = useQuery({
    queryKey: ['speech-languages'],
    queryFn: () => cloudApi.get('/api/rag/speech-languages'),
  });

  const addPhrase = async (e) => {
    e.preventDefault();
    if (!phrase.trim()) return;
    try {
      await cloudApi.post('/api/rag/adaptation-phrases', {
        phrase: phrase.trim(),
        language_category: (category || 'GENERAL').trim().toUpperCase(),
        description: description.trim() || null,
        is_active: true,
      });
      toast.success('Phrase added.');
      setPhrase('');
      setDescription('');
      queryClient.invalidateQueries({ queryKey: ['adaptation-phrases'] });
    } catch (err) {
      toast.error(err.message);
    }
  };

  const openEditPhrase = (row) => {
    setEditPhrase(row);
    setEditPhraseText(row.phrase || '');
    setEditCategory(row.language_category || 'GENERAL');
    setEditDesc(row.description || '');
  };

  const saveEditPhrase = async (e) => {
    e.preventDefault();
    if (!editPhrase) return;
    setSavingPhrase(true);
    try {
      await cloudApi.put(`/api/rag/adaptation-phrases/${editPhrase.phrase_id}`, {
        phrase: editPhraseText.trim(),
        language_category: editCategory.trim().toUpperCase(),
        description: editDesc.trim() || null,
      });
      toast.success('Phrase updated.');
      setEditPhrase(null);
      queryClient.invalidateQueries({ queryKey: ['adaptation-phrases'] });
    } catch (err) {
      toast.error(err.message);
    } finally {
      setSavingPhrase(false);
    }
  };

  const togglePhraseActive = async (id) => {
    try {
      await cloudApi.post(`/api/rag/adaptation-phrases/${id}/toggle-active`, {});
      toast.success('Phrase status updated.');
      queryClient.invalidateQueries({ queryKey: ['adaptation-phrases'] });
    } catch (err) {
      toast.error(err.message);
    }
  };

  const deletePhrase = async (id) => {
    try {
      await cloudApi.delete(`/api/rag/adaptation-phrases/${id}`);
      toast.success('Phrase removed.');
      queryClient.invalidateQueries({ queryKey: ['adaptation-phrases'] });
    } catch (err) {
      toast.error(err.message);
    }
  };

  const addLanguage = async (e) => {
    e.preventDefault();
    if (!langCode.trim() || !langName.trim()) return;
    try {
      await cloudApi.post('/api/rag/speech-languages', {
        language_code: langCode.trim().toLowerCase(),
        language_name: langName.trim(),
        is_default: langDefault,
        is_active: true,
      });
      toast.success('Language added.');
      setLangCode('');
      setLangName('');
      setLangDefault(false);
      queryClient.invalidateQueries({ queryKey: ['speech-languages'] });
    } catch (err) {
      toast.error(err.message);
    }
  };

  const toggleLanguage = async (code, action) => {
    try {
      await cloudApi.post(`/api/rag/speech-languages/${code}/${action}`, {});
      toast.success('Language updated.');
      queryClient.invalidateQueries({ queryKey: ['speech-languages'] });
    } catch (err) {
      toast.error(err.message);
    }
  };

  const deleteLanguage = async () => {
    if (!deleteLangTarget) return;
    try {
      await cloudApi.delete(`/api/rag/speech-languages/${deleteLangTarget.language_code}`);
      toast.success('Language deleted.');
      queryClient.invalidateQueries({ queryKey: ['speech-languages'] });
    } catch (err) {
      toast.error(err.message);
    } finally {
      setDeleteLangTarget(null);
    }
  };

  const phraseCols = useMemo(
    () => [
      { id: 'phrase', header: 'Phrase / Acronym', cell: ({ row }) => <span className="font-bold">{row.original.phrase}</span> },
      { id: 'cat', header: 'Category', cell: ({ row }) => <StatusBadge variant="info">{row.original.language_category || 'GENERAL'}</StatusBadge> },
      { id: 'desc', header: 'Notes / Translations', cell: ({ row }) => <span className="text-xs text-slate-500">{row.original.description || '—'}</span> },
      {
        id: 'active',
        header: 'Active',
        cell: ({ row }) => (
          <button type="button" onClick={() => togglePhraseActive(row.original.phrase_id)}>
            <StatusBadge variant={row.original.is_active ? 'success' : 'neutral'} dot>
              {row.original.is_active ? 'Active' : 'Disabled'}
            </StatusBadge>
          </button>
        ),
      },
      {
        id: 'actions',
        header: 'Actions',
        meta: { align: 'right' },
        cell: ({ row }) => (
          <div className="flex justify-end gap-1">
            <button type="button" onClick={() => openEditPhrase(row.original)} className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 dark:hover:text-slate-100">
              <Edit3 className="w-4 h-4" />
            </button>
            <button type="button" onClick={() => deletePhrase(row.original.phrase_id)} className="p-1.5 rounded-lg text-slate-500 hover:text-red-600">
              <Trash2 className="w-4 h-4" />
            </button>
          </div>
        ),
      },
    ],
    []
  );

  const langCols = useMemo(
    () => [
      { id: 'code', header: 'Code', cell: ({ row }) => <span className="font-mono font-bold text-xs">{row.original.language_code}</span> },
      { id: 'name', header: 'Language', cell: ({ row }) => <span className="font-semibold">{row.original.language_name}</span> },
      {
        id: 'default',
        header: 'Default',
        cell: ({ row }) => (
          <button type="button" onClick={() => toggleLanguage(row.original.language_code, 'toggle-default')}>
            <StatusBadge variant={row.original.is_default ? 'info' : 'neutral'}>
              {row.original.is_default ? 'Default' : 'Optional'}
            </StatusBadge>
          </button>
        ),
      },
      {
        id: 'active',
        header: 'Active',
        cell: ({ row }) => (
          <button type="button" onClick={() => toggleLanguage(row.original.language_code, 'toggle-active')}>
            <StatusBadge variant={row.original.is_active ? 'success' : 'neutral'} dot>
              {row.original.is_active ? 'Active' : 'Disabled'}
            </StatusBadge>
          </button>
        ),
      },
      {
        id: 'actions',
        header: 'Actions',
        meta: { align: 'right' },
        cell: ({ row }) => (
          <button
            type="button"
            onClick={() => setDeleteLangTarget(row.original)}
            className="p-1.5 rounded-lg text-slate-500 hover:text-red-600"
          >
            <Trash2 className="w-4 h-4" />
          </button>
        ),
      },
    ],
    []
  );

  return (
    <div className="space-y-5">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-extrabold text-slate-900 dark:text-slate-100 tracking-tight">Speech & Acronyms</h1>
        </div>
        <div className="inline-flex rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-1">
          <button
            type="button"
            onClick={() => setSubTab('phrases')}
            className={`px-3.5 py-1.5 rounded-lg text-xs font-bold ${subTab === 'phrases' ? 'bg-indigo-600 text-white' : 'text-slate-500'}`}
          >
            Acronyms & Phrases ({phrases.length})
          </button>
          <button
            type="button"
            onClick={() => setSubTab('languages')}
            className={`px-3.5 py-1.5 rounded-lg text-xs font-bold ${subTab === 'languages' ? 'bg-indigo-600 text-white' : 'text-slate-500'}`}
          >
            Languages ({languages.length})
          </button>
        </div>
      </div>

      {subTab === 'phrases' && (
        <>
          <form onSubmit={addPhrase} className="flex flex-wrap gap-2.5 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4">
            <input
              type="text"
              required
              value={phrase}
              onChange={(e) => setPhrase(e.target.value)}
              placeholder="New phrase or acronym (e.g. QIU)"
              className="flex-1 min-w-[180px] rounded-xl border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 px-3 py-2 text-sm"
            />
            <input
              type="text"
              value={category}
              onChange={(e) => setCategory(e.target.value)}
              placeholder="Category (CAMPUS, ACADEMIC...)"
              className="w-44 rounded-xl border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 px-3 py-2 text-sm"
            />
            <input
              type="text"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Description / meaning"
              className="flex-1 min-w-[200px] rounded-xl border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 px-3 py-2 text-sm"
            />
            <button type="submit" className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-indigo-600 text-white">
              <Plus className="w-4 h-4" /> Add
            </button>
          </form>
          <DataTable columns={phraseCols} data={phrases} loading={loadingPhrases} total={phrases.length} />
        </>
      )}

      {subTab === 'languages' && (
        <>
          <form onSubmit={addLanguage} className="flex flex-wrap items-center gap-2.5 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4">
            <input
              type="text"
              required
              maxLength={10}
              value={langCode}
              onChange={(e) => setLangCode(e.target.value)}
              placeholder="Code (e.g. id)"
              className="w-32 rounded-xl border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 px-3 py-2 text-sm font-mono"
            />
            <input
              type="text"
              required
              value={langName}
              onChange={(e) => setLangName(e.target.value)}
              placeholder="Language name (e.g. Indonesian)"
              className="flex-1 min-w-[200px] rounded-xl border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 px-3 py-2 text-sm"
            />
            <label className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-600 dark:text-slate-300 px-2">
              <input
                type="checkbox"
                checked={langDefault}
                onChange={(e) => setLangDefault(e.target.checked)}
                className="w-4 h-4 rounded text-indigo-600"
              />
              Default
            </label>
            <button type="submit" className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-indigo-600 text-white">
              <Plus className="w-4 h-4" /> Add Language
            </button>
          </form>
          <DataTable columns={langCols} data={languages} loading={loadingLangs} total={languages.length} />
        </>
      )}

      {editPhrase && (
        <div className="fixed inset-0 z-[85] flex items-center justify-center bg-slate-900/50 p-4" onClick={() => setEditPhrase(null)}>
          <div className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl space-y-4" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between">
              <h3 className="text-base font-bold">Edit Phrase</h3>
              <button type="button" onClick={() => setEditPhrase(null)} className="p-1 text-slate-400"><X className="w-4 h-4" /></button>
            </div>
            <form onSubmit={saveEditPhrase} className="space-y-3">
              <div>
                <label className="block text-xs font-bold uppercase text-slate-500 mb-1">Phrase *</label>
                <input type="text" required value={editPhraseText} onChange={(e) => setEditPhraseText(e.target.value)} className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm" />
              </div>
              <div>
                <label className="block text-xs font-bold uppercase text-slate-500 mb-1">Category *</label>
                <input type="text" required value={editCategory} onChange={(e) => setEditCategory(e.target.value)} className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm" />
              </div>
              <div>
                <label className="block text-xs font-bold uppercase text-slate-500 mb-1">Description</label>
                <input type="text" value={editDesc} onChange={(e) => setEditDesc(e.target.value)} className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm" />
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <button type="button" onClick={() => setEditPhrase(null)} className="px-4 py-2 rounded-xl text-sm font-semibold bg-slate-100 dark:bg-slate-800">Cancel</button>
                <button type="submit" disabled={savingPhrase} className="px-4 py-2 rounded-xl text-sm font-bold bg-indigo-600 text-white">{savingPhrase ? 'Saving...' : 'Save'}</button>
              </div>
            </form>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={Boolean(deleteLangTarget)}
        title="Delete Speech Language"
        message={`Delete language "${deleteLangTarget?.language_name}" (${deleteLangTarget?.language_code})?`}
        confirmLabel="Delete"
        onConfirm={deleteLanguage}
        onCancel={() => setDeleteLangTarget(null)}
      />
    </div>
  );
}
