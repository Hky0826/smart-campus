import { useCallback, useEffect, useState } from 'react';
import {
  CheckCircle2,
  FileCheck2,
  GraduationCap,
  LogOut,
  Moon,
  RefreshCw,
  ScanFace,
  ShieldAlert,
  ShieldCheck,
  Sun,
  Trash2,
} from 'lucide-react';
import { cloudApi, formatDateTime } from '../lib/cloudApi';
import { useTheme } from '../providers/ThemeProvider';
import { useToast } from '../providers/ToastProvider';
import { ConfirmDialog } from '../components/ui/ConfirmDialog';
import { LiveFaceCapture } from '../components/users/LiveFaceCapture';

const PORTAL_SSO_ERRORS = {
  domain_not_allowed: 'Please sign in with your official university Google account.',
  not_registered: 'Your university Google account is not yet registered in the Smart Campus directory. Please contact IT Support.',
  account_inactive: 'Your campus account is currently deactivated.',
  email_unverified: 'Your Google account email is not verified.',
  access_denied: 'Google sign-in was cancelled.',
  invalid_state: 'Your sign-in session expired. Please try again.',
  sso_disabled: 'Google SSO is not currently enabled on this server.',
  oauth_failed: 'Google sign-in failed. Please try again.',
};

function GoogleIcon() {
  return (
    <svg className="w-4 h-4 shrink-0" viewBox="0 0 24 24" aria-hidden="true">
      <path
        fill="#4285F4"
        d="M23.49 12.27c0-.79-.07-1.54-.2-2.27H12v4.51h6.47c-.29 1.48-1.14 2.73-2.4 3.58v3h3.86c2.26-2.09 3.56-5.17 3.56-8.82Z"
      />
      <path
        fill="#34A853"
        d="M12 24c3.24 0 5.95-1.08 7.93-2.91l-3.86-3c-1.08.72-2.45 1.16-4.07 1.16-3.13 0-5.78-2.11-6.73-4.96H1.29v3.09C3.26 21.3 7.31 24 12 24Z"
      />
      <path
        fill="#FBBC05"
        d="M5.27 14.29c-.25-.72-.38-1.49-.38-2.29s.14-1.57.38-2.29V6.62H1.29C.47 8.24 0 10.06 0 12s.47 3.76 1.29 5.38l3.98-3.09Z"
      />
      <path
        fill="#EA4335"
        d="M12 4.75c1.77 0 3.35.61 4.6 1.8l3.42-3.42C17.95 1.19 15.24 0 12 0 7.31 0 3.26 2.7 1.29 6.62l3.98 3.09c.95-2.85 3.6-4.96 6.73-4.96Z"
      />
    </svg>
  );
}

export function SelfEnrollPortalPage() {
  const { theme, toggleTheme } = useTheme();
  const toast = useToast();

  const [loading, setLoading] = useState(true);
  const [user, setUser] = useState(null);
  const [googleConfig, setGoogleConfig] = useState({ enabled: false, allowed_domains: [] });
  const [policy, setPolicy] = useState(null);
  const [ssoError, setSsoError] = useState('');

  // Consent state (never pre-ticked — explicit affirmative opt-in)
  const [acks, setAcks] = useState({});
  const [consentSubmitting, setConsentSubmitting] = useState(false);

  // Capture / Withdraw state
  const [showCapture, setShowCapture] = useState(false);
  const [confirmWithdraw, setConfirmWithdraw] = useState(false);
  const [withdrawing, setWithdrawing] = useState(false);

  const loadPortalState = useCallback(async () => {
    try {
      const [cfg, pol] = await Promise.all([
        cloudApi.get('/api/auth/google/config').catch(() => ({ enabled: false, allowed_domains: [] })),
        cloudApi.get('/api/self-enroll/consent/policy').catch(() => null),
      ]);
      setGoogleConfig({
        enabled: Boolean(cfg?.enabled),
        allowed_domains: Array.isArray(cfg?.allowed_domains) ? cfg.allowed_domains : [],
      });
      setPolicy(pol);

      const me = await cloudApi.get('/api/self-enroll/me');
      setUser(me);
      if (me?.consent?.has_consented && !me.face_enrolled) {
        setShowCapture(true);
      }
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const errCode = params.get('sso_error');
    if (errCode) {
      setSsoError(PORTAL_SSO_ERRORS[errCode] || 'Google sign-in failed. Please try again.');
      params.delete('sso_error');
      const nextQ = params.toString();
      window.history.replaceState({}, '', `${window.location.pathname}${nextQ ? `?${nextQ}` : ''}`);
    }
    loadPortalState();
  }, [loadPortalState]);

  const handleGoogleSignIn = () => {
    setSsoError('');
    const originParam = encodeURIComponent(window.location.origin);
    window.location.assign(`/api/auth/google/login?flow=portal&origin=${originParam}`);
  };

  const handleSignOut = async () => {
    try {
      await cloudApi.post('/api/self-enroll/logout', {});
    } catch {
      // ignore
    }
    setUser(null);
    setShowCapture(false);
    setAcks({});
  };

  const allChecked = Boolean(
    policy?.required_acknowledgements?.length &&
      policy.required_acknowledgements.every((item) => acks[item.key] === true)
  );

  const handleGrantConsent = async (e) => {
    e.preventDefault();
    if (!policy || !allChecked) return;
    setConsentSubmitting(true);
    try {
      await cloudApi.post('/api/self-enroll/consent', {
        policy_version: policy.version,
        acknowledgements: acks,
      });
      toast.success('Biometric consent recorded.');
      const updated = await cloudApi.get('/api/self-enroll/me');
      setUser(updated);
      setShowCapture(true);
    } catch (err) {
      toast.error(err?.message || 'Could not record consent.');
    } finally {
      setConsentSubmitting(false);
    }
  };

  const handleWithdrawConsent = async () => {
    setConfirmWithdraw(false);
    setWithdrawing(true);
    try {
      await cloudApi.post('/api/self-enroll/consent/withdraw', {});
      toast.success('Consent withdrawn and all stored Face ID data erased.');
      setShowCapture(false);
      setAcks({});
      const updated = await cloudApi.get('/api/self-enroll/me');
      setUser(updated);
    } catch (err) {
      toast.error(err?.message || 'Failed to withdraw consent.');
    } finally {
      setWithdrawing(false);
    }
  };

  const handleCaptureSuccess = async () => {
    toast.success('Face ID successfully registered to your account!');
    const updated = await cloudApi.get('/api/self-enroll/me');
    setUser(updated);
    setTimeout(() => setShowCapture(false), 1100);
  };

  if (loading) {
    return (
      <div className="min-h-screen flex flex-col items-center justify-center bg-slate-50 dark:bg-slate-950 text-slate-500">
        <div className="w-9 h-9 border-2 border-indigo-600 border-t-transparent rounded-full animate-spin mb-3" />
        <span className="text-sm font-medium">Loading Smart Campus Face ID Portal...</span>
      </div>
    );
  }

  return (
    <div className="min-h-[100dvh] bg-slate-50 dark:bg-slate-950 text-slate-900 dark:text-slate-100 flex flex-col">
      {/* Top navigation bar */}
      <header className="border-b border-slate-200 dark:border-slate-800 bg-white/80 dark:bg-slate-900/80 backdrop-blur-md sticky top-0 z-30">
        <div className="max-w-3xl mx-auto px-3 sm:px-6 h-14 sm:h-16 flex items-center justify-between gap-2">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-9 h-9 rounded-xl bg-indigo-600 text-white flex items-center justify-center shrink-0 shadow-xs">
              <ScanFace className="w-5 h-5" />
            </div>
            <div className="min-w-0">
              <div className="text-sm font-extrabold tracking-tight truncate">Smart Campus Face ID</div>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={toggleTheme}
              className="p-2 rounded-xl border border-slate-200 dark:border-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800"
              aria-label="Toggle theme"
            >
              {theme === 'light' ? <Moon className="w-4 h-4" /> : <Sun className="w-4 h-4" />}
            </button>
            {user && (
              <button
                type="button"
                onClick={handleSignOut}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-bold border border-slate-200 dark:border-slate-800 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                <LogOut className="w-3.5 h-3.5" /> Sign Out
              </button>
            )}
          </div>
        </div>
      </header>

      <main className="flex-1 w-full max-w-3xl mx-auto px-3 sm:px-6 py-4 sm:py-10">
        {!user ? (
          /* Unauthenticated Landing + Google SSO Card */
          <div className="max-w-md mx-auto bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl shadow-xl p-5 sm:p-8 space-y-5 sm:space-y-6">
            <div className="text-center space-y-2">
              <div className="w-14 h-14 mx-auto rounded-2xl bg-indigo-50 dark:bg-indigo-500/15 text-indigo-600 dark:text-indigo-400 flex items-center justify-center">
                <GraduationCap className="w-7 h-7" />
              </div>
              <h1 className="text-xl font-extrabold tracking-tight">Face ID Registration</h1>
            </div>

            {ssoError && (
              <div className="px-3.5 py-2.5 rounded-xl bg-rose-50 dark:bg-rose-500/10 border border-rose-200 dark:border-rose-500/20 text-xs font-semibold text-rose-700 dark:text-rose-400">
                {ssoError}
              </div>
            )}

            {googleConfig.enabled ? (
              <div className="space-y-2">
                <button
                  type="button"
                  onClick={handleGoogleSignIn}
                  className="w-full py-3 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-bold transition-colors shadow-sm flex items-center justify-center gap-2.5"
                >
                  <span className="p-1 rounded-md bg-white">
                    <GoogleIcon />
                  </span>
                  <span>Sign in with University Google</span>
                </button>
                {googleConfig.allowed_domains.length > 0 && (
                  <p className="text-center text-[11px] text-slate-500">
                    Requires @{googleConfig.allowed_domains.join(' or @')} account
                  </p>
                )}
              </div>
            ) : (
              <div className="p-3.5 rounded-xl bg-amber-50 dark:bg-amber-500/10 border border-amber-200 dark:border-amber-500/20 text-xs text-amber-800 dark:text-amber-300 flex items-start gap-2">
                <ShieldAlert className="w-4 h-4 shrink-0 mt-0.5" />
                <span>
                  Google SSO is not configured on this server yet. Ask an administrator to configure{' '}
                  <code className="font-mono">GOOGLE_CLIENT_ID</code> and{' '}
                  <code className="font-mono">GOOGLE_CLIENT_SECRET</code>.
                </span>
              </div>
            )}
          </div>
        ) : (
          /* Authenticated Portal Workspace */
          <div className="space-y-6">
            {/* Account Summary Banner */}
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4 shadow-xs">
              <div className="flex items-center gap-3.5 min-w-0">
                <div className="w-12 h-12 rounded-2xl bg-indigo-600 text-white font-extrabold text-base flex items-center justify-center shrink-0">
                  {((user.given_name?.[0] || '') + (user.family_name?.[0] || '')).toUpperCase() || 'U'}
                </div>
                <div className="min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <h1 className="text-base font-extrabold truncate">{user.full_name}</h1>
                    {user.identity_code && (
                      <span className="px-2 py-0.5 rounded-lg bg-slate-100 dark:bg-slate-800 text-[11px] font-mono text-slate-600 dark:text-slate-300">
                        {user.identity_type}: {user.identity_code}
                      </span>
                    )}
                  </div>
                  <p className="text-xs font-mono text-slate-500 truncate">{user.email}</p>
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                <span
                  className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold ${
                    user.face_enrolled
                      ? 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-500/30'
                      : 'bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-500/30'
                  }`}
                >
                  {user.face_enrolled ? (
                    <>
                      <CheckCircle2 className="w-3.5 h-3.5" /> Face ID Active
                    </>
                  ) : (
                    <>
                      <ScanFace className="w-3.5 h-3.5" /> Not Yet Enrolled
                    </>
                  )}
                </span>
              </div>
            </div>

            {/* Step 1: Explicit Biometric Consent Gate */}
            {!user.consent?.has_consented ? (
              <form
                onSubmit={handleGrantConsent}
                className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 sm:p-7 space-y-4 sm:space-y-5 shadow-xs"
              >
                <div className="flex items-start gap-3">
                  <div className="p-2.5 rounded-xl bg-indigo-50 dark:bg-indigo-500/15 text-indigo-600 dark:text-indigo-400 shrink-0">
                    <FileCheck2 className="w-5 h-5" />
                  </div>
                  <div>
                    <h2 className="text-lg font-extrabold tracking-tight">
                      {policy?.title || 'Biometric Data Consent'}
                    </h2>
                    <span className="inline-block mt-1 text-[11px] font-mono px-2 py-0.5 rounded-md bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
                      v{policy?.version || '2026-11-v1.0'}
                    </span>
                  </div>
                </div>

                {user.consent?.status === 'WITHDRAWN' && (
                  <div className="p-3.5 rounded-xl bg-amber-50 dark:bg-amber-500/10 border border-amber-200 dark:border-amber-500/20 text-xs text-amber-800 dark:text-amber-300">
                    Consent withdrawn on {formatDateTime(user.consent.withdrawn_at)}.
                  </div>
                )}

                <div className="space-y-3 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/50 p-3.5 sm:p-4 max-h-[42dvh] sm:max-h-72 overflow-y-auto">
                  {(policy?.sections || []).map((sec) => (
                    <div key={sec.id} className="space-y-1">
                      <h3 className="text-xs font-bold text-slate-900 dark:text-slate-100">{sec.heading}</h3>
                      <p className="text-xs leading-relaxed text-slate-600 dark:text-slate-400">{sec.body}</p>
                    </div>
                  ))}
                </div>

                <div className="space-y-2.5">
                  {(policy?.required_acknowledgements || []).map((item) => (
                    <label
                      key={item.key}
                      className="flex items-start gap-3 p-3 rounded-xl border border-slate-200 dark:border-slate-800 hover:border-indigo-400 cursor-pointer bg-white dark:bg-slate-950/40 transition-colors"
                    >
                      <input
                        type="checkbox"
                        checked={Boolean(acks[item.key])}
                        onChange={(e) => setAcks((prev) => ({ ...prev, [item.key]: e.target.checked }))}
                        className="mt-0.5 w-4 h-4 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500 shrink-0"
                      />
                      <span className="text-xs leading-relaxed text-slate-700 dark:text-slate-200">
                        {item.label}
                      </span>
                    </label>
                  ))}
                </div>

                <div className="flex justify-end pt-2">
                  <button
                    type="submit"
                    disabled={!allChecked || consentSubmitting}
                    className="w-full sm:w-auto min-h-[44px] sm:min-h-0 inline-flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl text-xs font-bold text-white bg-indigo-600 hover:bg-indigo-700 disabled:opacity-40 shadow-sm shrink-0"
                  >
                    <ShieldCheck className="w-4 h-4" />
                    <span>{consentSubmitting ? 'Saving...' : 'I Agree & Continue'}</span>
                  </button>
                </div>
              </form>
            ) : showCapture ? (
              /* Step 2: Live Guided Camera Capture */
              <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 sm:p-6 space-y-3.5 sm:space-y-4 shadow-xs">
                <h2 className="text-base font-extrabold">Live Face Capture</h2>

                <LiveFaceCapture
                  endpoints={{
                    start: '/api/self-enroll/live/start',
                    frame: '/api/self-enroll/live/frame',
                    progress: '/api/self-enroll/live/progress',
                    complete: '/api/self-enroll/live/complete',
                  }}
                  onCancel={user.face_enrolled ? () => setShowCapture(false) : undefined}
                  onSuccess={handleCaptureSuccess}
                />
              </div>
            ) : (
              /* Enrolled Status & Privacy Controls */
              <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 sm:p-6 space-y-5 shadow-xs">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
                  <div className="flex items-start gap-3">
                    <div className="p-2.5 rounded-xl bg-emerald-50 dark:bg-emerald-500/15 text-emerald-600 dark:text-emerald-400">
                      <ShieldCheck className="w-6 h-6" />
                    </div>
                    <div>
                      <h2 className="text-base font-extrabold">Face ID Registered</h2>
                      <p className="text-xs text-slate-500 mt-0.5">
                        {user.enrolled_poses?.length || 0} poses · Consented {formatDateTime(user.consent?.consented_at)}
                      </p>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => setShowCapture(true)}
                    className="w-full sm:w-auto min-h-[44px] sm:min-h-0 inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-xs font-bold text-white bg-indigo-600 hover:bg-indigo-700 shadow-sm"
                  >
                    <RefreshCw className="w-3.5 h-3.5" /> Update Face ID
                  </button>
                </div>

                {user.enrolled_poses?.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {user.enrolled_poses.map((pose) => (
                      <span
                        key={pose}
                        className="px-2.5 py-1 rounded-lg text-xs font-mono font-semibold bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300"
                      >
                        {pose}
                      </span>
                    ))}
                  </div>
                )}

                <div className="pt-4 border-t border-slate-200 dark:border-slate-800 flex justify-end">
                  <button
                    type="button"
                    disabled={withdrawing}
                    onClick={() => setConfirmWithdraw(true)}
                    className="w-full sm:w-auto min-h-[44px] sm:min-h-0 inline-flex items-center justify-center gap-1.5 px-3.5 py-2.5 sm:py-2 rounded-xl text-xs font-bold border border-rose-200 dark:border-rose-900/50 bg-rose-50 dark:bg-rose-500/10 text-rose-700 dark:text-rose-400 hover:bg-rose-100 shrink-0 disabled:opacity-50"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    <span>{withdrawing ? 'Deleting...' : 'Withdraw Consent & Delete Data'}</span>
                  </button>
                </div>
              </div>
            )}
          </div>
        )}
      </main>

      <ConfirmDialog
        open={confirmWithdraw}
        title="Withdraw Consent & Delete Face ID Data"
        message="This will record your consent withdrawal and permanently delete all stored facial photographs and biometric templates from Smart Campus servers and edge terminals. You can re-enroll anytime later. Continue?"
        confirmLabel="Withdraw & Delete Permanently"
        onConfirm={handleWithdrawConsent}
        onCancel={() => setConfirmWithdraw(false)}
      />
    </div>
  );
}
