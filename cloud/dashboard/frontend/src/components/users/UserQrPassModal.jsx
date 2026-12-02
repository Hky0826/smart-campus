import { useState } from 'react';
import { Copy, Download, QrCode, X } from 'lucide-react';
import { cloudApi, formatDateTime } from '../../lib/cloudApi';
import { useToast } from '../../providers/ToastProvider';

export function UserQrPassModal({ open, user, onClose }) {
  const toast = useToast();
  const [validHours, setValidHours] = useState(24);
  const [issuing, setIssuing] = useState(false);
  const [passData, setPassData] = useState(null);

  if (!open || !user) return null;

  const handleIssue = async () => {
    setIssuing(true);
    try {
      const res = await cloudApi.post(`/api/iam/users/${user.user_id}/qr-pass?valid_hours=${validHours}`, {});
      setPassData(res);
      toast.success('Signed temporary QR access pass issued.');
    } catch (err) {
      toast.error(err.message || 'Failed to issue QR pass.');
    } finally {
      setIssuing(false);
    }
  };

  const handleCopy = async () => {
    if (!passData?.pass_token) return;
    try {
      await navigator.clipboard.writeText(passData.pass_token);
      toast.success('QR pass token copied to clipboard.');
    } catch {
      toast.error('Clipboard copy unavailable.');
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 backdrop-blur-sm p-4">
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl shadow-2xl w-full max-w-md overflow-hidden">
        <div className="flex items-center justify-between px-5 py-4 border-b border-slate-200 dark:border-slate-800">
          <div className="flex items-center gap-2">
            <QrCode className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
            <h2 className="text-sm font-extrabold text-slate-900 dark:text-slate-100">
              Temporary QR Access Pass
            </h2>
          </div>
          <button
            type="button"
            onClick={() => {
              setPassData(null);
              onClose();
            }}
            className="p-1.5 rounded-lg text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 space-y-4">
          <div className="text-xs text-slate-600 dark:text-slate-400">
            Issue an offline-verifiable HMAC-signed QR credential for{' '}
            <span className="font-bold text-slate-900 dark:text-slate-100">{user.full_name}</span> (biometric fallback
            or visitor entry).
          </div>

          <div className="flex items-center gap-2">
            <select
              value={validHours}
              onChange={(e) => setValidHours(parseInt(e.target.value, 10))}
              className="flex-1 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-xs font-semibold"
            >
              <option value={4}>Valid for 4 hours</option>
              <option value={12}>Valid for 12 hours</option>
              <option value={24}>Valid for 24 hours</option>
              <option value={72}>Valid for 3 days (72h)</option>
              <option value={168}>Valid for 7 days (168h)</option>
            </select>
            <button
              type="button"
              disabled={issuing}
              onClick={handleIssue}
              className="px-4 py-2 rounded-xl text-xs font-bold bg-indigo-600 hover:bg-indigo-700 text-white disabled:opacity-50"
            >
              {issuing ? 'Generating...' : passData ? 'Regenerate' : 'Generate Pass'}
            </button>
          </div>

          {passData && (
            <div className="space-y-3 pt-2 border-t border-slate-200 dark:border-slate-800">
              {passData.qr_svg_data_uri && (
                <div className="flex justify-center p-4 bg-white rounded-xl border border-slate-200">
                  <img
                    src={passData.qr_svg_data_uri}
                    alt="Temporary QR Access Pass"
                    className="w-48 h-48 object-contain"
                  />
                </div>
              )}

              <div className="text-[11px] text-slate-500 space-y-0.5 font-mono">
                <div>Pass ID: {passData.pass_id}</div>
                <div>Expires: {formatDateTime(passData.valid_until)}</div>
              </div>

              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={handleCopy}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-xl text-xs font-bold border border-slate-200 dark:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800"
                >
                  <Copy className="w-3.5 h-3.5" /> Copy Token
                </button>
                {passData.qr_svg_data_uri && (
                  <a
                    href={passData.qr_svg_data_uri}
                    download={`qr-pass-${user.user_id}-${passData.pass_id}.svg`}
                    className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-xl text-xs font-bold bg-emerald-600 hover:bg-emerald-700 text-white"
                  >
                    <Download className="w-3.5 h-3.5" /> Download SVG
                  </a>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
