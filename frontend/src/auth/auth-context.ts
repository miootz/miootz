import { createContext } from 'react';
import type { MeResponse, Specialty } from '../api/meApi';

export type AuthState = {
  me: MeResponse | null;
  tokens: { accessToken: string } | null;
  loading: boolean;
  error: string | null;
  refresh: () => Promise<void>;
  savePosition: (field: 'primary_specialty' | 'secondary_specialty', value: Specialty | null) => Promise<void>;
  login: () => Promise<void>;
  activateNative?: () => Promise<void>;
  authMode?: "native" | "demo";
  logout: () => Promise<void>;
};

export const AuthContext = createContext<AuthState | null>(null);
