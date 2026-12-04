import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { cloudApi, setUnauthorizedHandler } from '../lib/cloudApi';

const AuthContext = createContext({
  admin: null,
  loading: true,
  isAuthenticated: false,
  sessionExpired: false,
  sessionExpiresAt: null,
  secondsRemaining: null,
  extending: false,
  login: async () => {},
  logout: async () => {},
  extendSession: async () => {},
  canAccess: () => false,
});

function readCachedAdmin() {
  const email = localStorage.getItem('email') || '';
  const adminType = localStorage.getItem('admin_type') || '';
  if (!email && !adminType) return null;
  return {
    admin_id: localStorage.getItem('admin_id') || '',
    admin_type: adminType,
    email,
    full_name: localStorage.getItem('full_name') || 'Admin',
  };
}

function saveAdminToStorage(normalized) {
  localStorage.setItem('admin_type', normalized.admin_type || '');
  localStorage.setItem('email', normalized.email || '');
  localStorage.setItem('full_name', normalized.full_name || 'Admin');
  localStorage.setItem('admin_id', String(normalized.admin_id || ''));
}

export function AuthProvider({ children }) {
  const queryClient = useQueryClient();
  const [admin, setAdmin] = useState(null);
  const [loading, setLoading] = useState(true);
  const [sessionExpired, setSessionExpired] = useState(false);
  const [sessionExpiresAt, setSessionExpiresAt] = useState(null);
  const [secondsRemaining, setSecondsRemaining] = useState(null);
  const [extending, setExtending] = useState(false);
  const adminRef = useRef(null);
  adminRef.current = admin;

  const clearSession = useCallback(() => {
    setAdmin(null);
    setSessionExpired(false);
    setSessionExpiresAt(null);
    setSecondsRemaining(null);
    localStorage.removeItem('admin_type');
    localStorage.removeItem('email');
    localStorage.removeItem('full_name');
    localStorage.removeItem('admin_id');
  }, []);

  const syncSessionExpiry = useCallback(async () => {
    try {
      const info = await cloudApi.get('/api/auth/session');
      if (info?.expires_at) {
        const expDate = new Date(info.expires_at);
        if (!Number.isNaN(expDate.getTime())) {
          setSessionExpiresAt(expDate);
          const rem = Math.max(0, Math.floor((expDate.getTime() - Date.now()) / 1000));
          setSecondsRemaining(rem);
          if (info.expired) {
            setSessionExpired(true);
          }
        }
      }
      return info;
    } catch {
      return null;
    }
  }, []);

  const handleUnauthorized = useCallback(() => {
    if (adminRef.current) {
      setSessionExpired(true);
      setSecondsRemaining(0);
    } else {
      clearSession();
    }
  }, [clearSession]);

  useEffect(() => {
    setUnauthorizedHandler(handleUnauthorized);
    let active = true;

    cloudApi
      .get('/api/auth/me')
      .then(async (data) => {
        if (!active) return;
        const normalized = {
          admin_id: data.admin_id,
          admin_type: data.admin_type || '',
          email: data.user?.email || data.email || '',
          full_name: data.user?.full_name || data.full_name || 'Admin',
          user_id: data.user_id || data.user?.user_id,
        };
        setAdmin(normalized);
        setSessionExpired(false);
        saveAdminToStorage(normalized);
        await syncSessionExpiry();
      })
      .catch(async () => {
        if (!active) return;
        // Check if an expired-but-extendable session cookie is still present
        const info = await cloudApi.get('/api/auth/session').catch(() => null);
        if (!active) return;
        if (info?.expired && info?.can_extend) {
          const cached = readCachedAdmin() || {
            admin_id: '',
            admin_type: '',
            email: '',
            full_name: 'Admin',
          };
          setAdmin(cached);
          setSessionExpired(true);
          setSecondsRemaining(0);
          if (info.expires_at) {
            const expDate = new Date(info.expires_at);
            if (!Number.isNaN(expDate.getTime())) setSessionExpiresAt(expDate);
          }
        } else {
          setAdmin(null);
          setSessionExpired(false);
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, [handleUnauthorized, syncSessionExpiry]);

  // Keep remaining-seconds countdown fresh so we can warn before expiry and lock on 0
  useEffect(() => {
    if (!admin || !sessionExpiresAt || sessionExpired) return undefined;

    const tick = () => {
      const rem = Math.max(0, Math.floor((sessionExpiresAt.getTime() - Date.now()) / 1000));
      setSecondsRemaining(rem);
      if (rem === 0) {
        setSessionExpired(true);
      }
    };

    tick();
    const intervalMs = secondsRemaining !== null && secondsRemaining <= 120 ? 1000 : 10000;
    const timer = window.setInterval(tick, intervalMs);
    return () => window.clearInterval(timer);
  }, [admin, sessionExpiresAt, sessionExpired, secondsRemaining !== null && secondsRemaining <= 120]);

  const login = async (email, password) => {
    const formData = new URLSearchParams();
    formData.append('email', email);
    formData.append('password', password);
    const data = await cloudApi.post('/api/auth/login', formData);
    const normalized = {
      admin_id: data.admin_id,
      admin_type: data.admin_type || '',
      email: data.email || email,
      full_name: data.full_name || 'Admin',
    };
    setAdmin(normalized);
    setSessionExpired(false);
    saveAdminToStorage(normalized);
    await syncSessionExpiry();
    queryClient.invalidateQueries();
    return normalized;
  };

  const extendSession = async () => {
    setExtending(true);
    try {
      const data = await cloudApi.post('/api/auth/extend', {});
      const normalized = {
        admin_id: data.admin_id,
        admin_type: data.admin_type || '',
        email: data.email || adminRef.current?.email || '',
        full_name: data.full_name || adminRef.current?.full_name || 'Admin',
        user_id: data.user_id,
      };
      setAdmin(normalized);
      saveAdminToStorage(normalized);
      if (data.expires_at) {
        const expDate = new Date(data.expires_at);
        if (!Number.isNaN(expDate.getTime())) {
          setSessionExpiresAt(expDate);
          setSecondsRemaining(Math.max(0, Math.floor((expDate.getTime() - Date.now()) / 1000)));
        }
      }
      setSessionExpired(false);
      queryClient.invalidateQueries();
      return normalized;
    } finally {
      setExtending(false);
    }
  };

  const logout = async () => {
    try {
      await cloudApi.post('/api/auth/logout', {});
    } catch {
      // ignore network error on logout
    }
    clearSession();
  };

  const canAccess = useCallback(
    (moduleName) => {
      if (!admin) return false;
      const role = admin.admin_type;
      if (moduleName === 'overview') return true;
      if (role === 'SUPER_ADMIN') return true;
      if (role === 'CONTENT_ADMIN') return moduleName === 'rag';
      if (role === 'SYSTEM_ADMIN') return ['iam', 'academics'].includes(moduleName);
      return false;
    },
    [admin]
  );

  return (
    <AuthContext.Provider
      value={{
        admin,
        loading,
        isAuthenticated: Boolean(admin),
        sessionExpired,
        sessionExpiresAt,
        secondsRemaining,
        extending,
        login,
        logout,
        extendSession,
        canAccess,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuthSession() {
  return useContext(AuthContext);
}
