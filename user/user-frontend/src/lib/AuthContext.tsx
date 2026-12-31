'use client';
import React, {
  createContext,
  useContext,
  useState,
  useEffect,
  useCallback,
} from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { decodeToken } from '@/lib/decodeToken';
import axiosWithAuth from '@/lib/axiosWithAuth';

export interface AppUser {
  id: number;
  nickname: string;
  email?: string;
  tier?: string;
}

interface AuthContextType {
  user: AppUser | null;
  token: string | null;
  isAuthenticated: boolean;
  isAuthLoading: boolean;
  setToken: (token: string | null) => void;
  refreshSession: () => Promise<boolean>;
  logout: () => void;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export const AuthProvider = ({ children }: { children: React.ReactNode }) => {
  const queryClient = useQueryClient();
  const [token, setTokenState] = useState<string | null>(null);
  const [hasSession, setHasSession] = useState(false);
  const [isAuthLoading, setAuthLoading] = useState(true);

  useEffect(() => {
    const stored = localStorage.getItem('auth_token');
    setTokenState(stored);
    // The primary login flow uses an HttpOnly session cookie, which cannot be
    // read from JavaScript. Probe /auth/me once after hydration.
    setHasSession(true);
    setAuthLoading(false);
  }, []);

  const decoded = token ? decodeToken(token) : null;
  const isPermanent = !!token && decoded?.temporary !== true;

  const { data: user, error } = useQuery<AppUser>({
    queryKey: ['me'],
    queryFn: () => axiosWithAuth.get('/auth/me').then((res) => res.data),
    enabled: !isAuthLoading && (isPermanent || hasSession),
    retry: false,
  });

  useEffect(() => {
    if ((isPermanent || hasSession) && error) {
      localStorage.removeItem('auth_token');
      setTokenState(null);
      setHasSession(false);
      queryClient.removeQueries({ queryKey: ['me'] });
    }
  }, [error, hasSession, isPermanent, queryClient]);

  const refreshSession = useCallback(async (): Promise<boolean> => {
    setHasSession(true);
    try {
      const currentUser = await queryClient.fetchQuery<AppUser>({
        queryKey: ['me'],
        queryFn: () => axiosWithAuth.get('/auth/me').then((res) => res.data),
        staleTime: 0,
      });
      setHasSession(Boolean(currentUser));
      return Boolean(currentUser);
    } catch {
      setHasSession(false);
      queryClient.removeQueries({ queryKey: ['me'] });
      return false;
    }
  }, [queryClient]);

  const isAuthenticated = Boolean((isPermanent || hasSession) && user);

  const setToken = useCallback(
    async (newToken: string | null) => {
      if (newToken) {
        localStorage.setItem('auth_token', newToken);
        setTokenState(newToken);
        const d = decodeToken(newToken);
        if (d?.temporary !== true) {
          try {
            await queryClient.fetchQuery({
              queryKey: ['me'],
              queryFn: () =>
                axiosWithAuth.get('/auth/me').then((res) => res.data),
            });
            setHasSession(true);
          } catch {
            localStorage.removeItem('auth_token');
            setTokenState(null);
            setHasSession(false);
          }
        }
      } else {
        localStorage.removeItem('auth_token');
        setTokenState(null);
        setHasSession(false);
        queryClient.removeQueries({ queryKey: ['me'] });
      }
    },
    [queryClient],
  );

  const logout = useCallback(() => {
    void axiosWithAuth.post('/auth/logout').catch(() => undefined);
    localStorage.removeItem('auth_token');
    setTokenState(null);
    setHasSession(false);
    queryClient.removeQueries({ queryKey: ['me'] });
    queryClient.clear();
  }, [queryClient]);

  return (
    <AuthContext.Provider
      value={{
        user: user || null,
        token,
        isAuthenticated,
        isAuthLoading,
        setToken,
        refreshSession,
        logout,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (!context) throw new Error('useAuth must be used within AuthProvider');
  return context;
};
