import {useCallback, useEffect, useState} from 'react';
import {ToastViewport} from '@astryxdesign/core/Toast';
import {Spinner} from '@astryxdesign/core/Spinner';
import {VStack} from '@astryxdesign/core/Layout';
import {api, getToken, setToken, type Profile} from './api';
import {AuthScreen} from './AuthScreen';
import {Genie} from './Genie';

export function App() {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [checking, setChecking] = useState(!!getToken());

  useEffect(() => {
    if (!getToken()) return;
    api<{user: Profile}>('/api/me')
      .then((r) => setProfile(r.user))
      .catch(() => setToken(null))
      .finally(() => setChecking(false));
  }, []);

  const onAuthed = useCallback(async (token: string) => {
    setToken(token);
    const r = await api<{user: Profile}>('/api/me');
    setProfile(r.user);
  }, []);

  const logout = useCallback(async () => {
    try { await api('/api/auth/logout', {method: 'POST', body: {}}); } catch { /* token may be expired */ }
    setToken(null); setProfile(null);
  }, []);

  return (
    <>
      {checking ? (
        <VStack height="100dvh" hAlign="center" vAlign="center"><Spinner label="Loading" /></VStack>
      ) : profile ? (
        <Genie profile={profile} onLogout={logout} />
      ) : (
        <AuthScreen onAuthed={onAuthed} />
      )}
      <ToastViewport />
    </>
  );
}
