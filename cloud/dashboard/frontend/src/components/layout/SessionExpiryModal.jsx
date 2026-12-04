import { useEffect, useState } from 'react';
import { Clock, KeyRound, LogOut, RefreshCw, ShieldAlert } from 'lucide-react';
import { useAuthSession } from '../../providers/AuthProvider';
import { useToast } from '../../providers/ToastProvider';

function formatCountdown(seconds) {
  if (seconds === null || seconds === undefined) return '';
  const s = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(s / 60);
  const rem = s % 60;
  if (mins >= 1) {
    return `${mins}m ${String(rem).padStart(2, '0')}s`;
  }
  return `${rem}s`;
}

export function SessionExpiryModal() {
  const {
    admin,
    sessionExpired,
    secondsRemaining,
    extending,
    extendSession,
    login,
    logout,
  } = useAuthSession();
  const toast = useToast();

  const [needsPassword, setNeedsPassword] = useState(false);
  const [email, setEmail] = useState(admin?.email || '');
  const [password, setPassword] = useState('');
  const [errorMsg, setErrorMsg] = useState('');
  const [reauthing, setReauthing] = useState(false);

  useEffect(() => {
    if (admin?.email) setEmail(admin.email);
  }, [admin?.email]);

  useEffect(() => {
    if (!sessionExpired) {
      setNeedsPassword(false);
      setPassword('');
      setErrorMsg('');
    }
  }, [sessionExpired]);

  const handleExtend = async () => {
    setErrorMsg('');
    try {
      await extendSession();
      toast.success('Admin session extended.');
    } catch (err) {
      setErrorMsg(err.message || 'Could not extend session. Please enter your password to continue.');
      setNeedsPassword(true);
    }
  };

  const handleInlineLogin = async (e) => {
    e.preventDefault();
    if (!email.trim() || !password) return;
    setReauthing(true);
    setErrorMsg('');
    try {
      await login(email.trim(), password);
      setPassword('');
      setNeedsPassword(false);
      toast.success('Session restored.');
    } catch (err) {
      setErrorMsg(err.message || 'Incorrect email or password.');
    } finally {
      setReauthing(false);
    }
  };

  // Proactive expiring-soon pill (< 5 minutes remaining)
  if (!sessionExpired && secondsRemaining !== null && secondsRemaining > 0 && secondsRemaining <= 300) {
    return (
      <div className="fixed bottom-4 right-4 z-[90] flex items-center gap-3 px-4 py-2.5 rounded-2xl border border-amber-300 dark:border-amber-500/40 bg-amber-50/95 dark:bg-slate-900/95 text-amber-900 dark:text-amber-200 shadow-xl backdrop-blur-xs">
        <Clock className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0" />
        <span className="text-xs font-semibold tabular-nums">
          Session expires in <strong className="font-extrabold">{formatCountdown(secondsRemaining)}</strong>
        </span>
        <button
          type="button"
          disabled={extending}
          onClick={handleExtend}
          className="inline-flex items-center gap-1 px-3 py-1 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white disabled:opacity-50 transition-colors"
        >
          <RefreshCw className={`w-3 h-3 ${extending ? 'animate-spin' : ''}`} />
          {extending ? 'Extending...' : 'Extend'}
        </button>
      </div>
    );
  }

  if (!sessionExpired) return null;

  return (
    <div className="fixed inset-0 z-[120] flex items-center justify-center bg-slate-950/60 backdrop-blur-xs p-4">
      <div className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-2xl p-6 space-y-5">
        <div className="flex items-start gap-3.5">
          <div className="w-11 h-11 rounded-2xl bg-amber-100 dark:bg-amber-500/15 text-amber-600 dark:text-amber-400 flex items-center justify-center shrink-0">
            <ShieldAlert className="w-5 h-5" />
          </div>
          <div className="min-w-0">
            <h2 className="text-base font-extrabold text-slate-900 dark:text-slate-100">
              Admin Session Expired
            </h2>
            <p className="text-xs text-slate-500 dark:text-slate-400 mt-1 leading-relaxed">
              Your dashboard session has expired. Extend your session to continue right where you left off without losing unsaved work.
            </p>
          </div>
        </div>

        {admin?.email && !needsPassword && (
          <div className="px-3.5 py-2.5 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 flex items-center justify-between text-xs">
            <span className="text-slate-500">Signed in as</span>
            <span className="font-bold text-slate-800 dark:text-slate-200 truncate ml-2">{admin.email}</span>
          </div>
        )}

        {errorMsg && (
          <div className="p-3 rounded-xl bg-red-50 dark:bg-red-500/10 border border-red-200 dark:border-red-500/30 text-xs font-medium text-red-700 dark:text-red-300">
            {errorMsg}
          </div>
        )}

        {!needsPassword ? (
          <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-end gap-2.5 pt-1">
            <button
              type="button"
              onClick={logout}
              className="inline-flex items-center justify-center gap-1.5 px-4 py-2.5 rounded-xl text-xs font-bold border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800 transition-colors"
            >
              <LogOut className="w-3.5 h-3.5" /> Sign Out
            </button>
            <button
              type="button"
              disabled={extending}
              onClick={handleExtend}
              className="inline-flex items-center justify-center gap-1.5 px-5 py-2.5 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white shadow-sm disabled:opacity-50 transition-colors"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${extending ? 'animate-spin' : ''}`} />
              {extending ? 'Extending Session...' : 'Extend Session'}
            </button>
          </div>
        ) : (
          <form onSubmit={handleInlineLogin} className="space-y-3">
            <div>
              <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-1">
                Admin Email
              </label>
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 text-xs font-medium text-slate-900 dark:text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-1">
                Password
              </label>
              <input
                type="password"
                required
                autoFocus
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Enter your password to resume..."
                className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 text-xs font-medium text-slate-900 dark:text-slate-100"
              />
            </div>
            <div className="flex items-center justify-end gap-2.5 pt-1">
              <button
                type="button"
                onClick={logout}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800"
              >
                <LogOut className="w-3.5 h-3.5" /> Sign Out
              </button>
              <button
                type="submit"
                disabled={reauthing}
                className="inline-flex items-center gap-1.5 px-5 py-2 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white disabled:opacity-50"
              >
                <KeyRound className="w-3.5 h-3.5" />
                {reauthing ? 'Signing In...' : 'Resume Session'}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
