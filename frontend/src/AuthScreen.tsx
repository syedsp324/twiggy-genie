import {useState} from 'react';
import {HStack, VStack} from '@astryxdesign/core/Layout';
import {Card} from '@astryxdesign/core/Card';
import {Heading, Text} from '@astryxdesign/core/Text';
import {Button} from '@astryxdesign/core/Button';
import {TextInput} from '@astryxdesign/core/TextInput';
import {Selector} from '@astryxdesign/core/Selector';
import {SegmentedControl, SegmentedControlItem} from '@astryxdesign/core/SegmentedControl';
import {ToggleButton} from '@astryxdesign/core/ToggleButton';
import {Banner} from '@astryxdesign/core/Banner';
import {Token} from '@astryxdesign/core/Token';
import {api, ALLERGENS, CITIES, DIETS} from './api';
import {HairlineBowl} from './HairlineBowl';

export function AuthScreen({onAuthed}: {onAuthed: (token: string) => Promise<void>}) {
  const [mode, setMode] = useState<'login' | 'signup'>('login');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [f, setF] = useState({email: '', password: '', name: '', city: 'Bengaluru', address: '', diet: 'nonveg', budget: '500'});
  const [allergens, setAllergens] = useState<string[]>([]);
  const set = (k: keyof typeof f) => (v: string) => setF((p) => ({...p, [k]: v}));

  const submit = async () => {
    setBusy(true); setError('');
    try {
      const body = mode === 'login'
        ? {email: f.email, password: f.password}
        : {...f, budget: Number(f.budget) || 500, allergens};
      const r = await api<{token: string}>(`/api/auth/${mode}`, {body, token: null});
      await onAuthed(r.token);
    } catch (e: any) { setError(e.message || 'Something went wrong'); }
    finally { setBusy(false); }
  };

  return (
    <HStack className="auth-shell" wrap="wrap" hAlign="center" vAlign="center" gap={8} padding={6} style={{minHeight: '100dvh'}}>
      <VStack className="auth-hero" gap={4} style={{maxWidth: 440, flex: '1 1 320px'}}>
        <HStack gap={2} vAlign="center">
          <span className="logo-mark" aria-hidden="true">T</span>
          <Heading level={3}>Twiggy Genie</Heading>
        </HStack>
        <Heading level={1}>Hungry? Just say it.</Heading>
        <Text color="secondary" size="lg">
          Tell Genie what you feel like. It finds the right dish, respects your diet and allergies,
          shows you the cart, and orders only when you say yes.
        </Text>
        <Card padding={0} style={{overflow: 'hidden'}}>
          <HairlineBowl play />
        </Card>
        <HStack gap={2} wrap="wrap">
          <Token label="Allergen-safe by code" />
          <Token label="Asks before it orders" />
          <Token label="Works from any MCP client" />
        </HStack>
      </VStack>

      <Card padding={6} style={{width: '100%', maxWidth: 460, flex: '1 1 340px'}}>
        <VStack gap={4}>
          <SegmentedControl label="Account" value={mode} onChange={(v: string) => { setMode(v as any); setError(''); }}>
            <SegmentedControlItem value="login" label="Log in" />
            <SegmentedControlItem value="signup" label="Sign up" />
          </SegmentedControl>
          <Heading level={3}>{mode === 'login' ? 'Welcome back' : 'Create your profile'}</Heading>
          {error && <Banner status="error" title={error} />}
          {mode === 'signup' && <TextInput label="Name" value={f.name} onChange={set('name')} />}
          <TextInput label="Email" type="email" value={f.email} onChange={set('email')} />
          <TextInput label="Password" type="password" value={f.password} onChange={set('password')}
            onEnter={mode === 'login' ? submit : undefined}
            description={mode === 'signup' ? 'At least 8 characters' : undefined} />
          {mode === 'signup' && (
            <>
              <HStack gap={3} wrap="wrap">
                <Selector label="City" value={f.city} onChange={(v: string | null) => set('city')(v || '')} options={CITIES.map((c) => ({value: c, label: c}))} />
                <TextInput label="Daily budget (₹)" value={f.budget} onChange={set('budget')} />
              </HStack>
              <TextInput label="Delivery address" value={f.address} onChange={set('address')} />
              <Selector label="Diet" value={f.diet} onChange={(v: string | null) => set('diet')(v || '')} options={DIETS.map(([v, l]) => ({value: v, label: l}))} />
              <VStack gap={2}>
                <Text weight="semibold">Allergens to avoid</Text>
                <HStack gap={2} wrap="wrap">
                  {ALLERGENS.map((a) => (
                    <ToggleButton key={a} label={a.replace('_', ' ')} size="sm"
                      isPressed={allergens.includes(a)}
                      onPressedChange={(on: boolean) => setAllergens((p) => on ? [...p, a] : p.filter((x) => x !== a))}>
                      {a.replace('_', ' ')}
                    </ToggleButton>
                  ))}
                </HStack>
              </VStack>
            </>
          )}
          <Button label={mode === 'login' ? 'Log in' : 'Create account'} variant="primary" isLoading={busy} onClick={submit} width="100%" />
        </VStack>
      </Card>
    </HStack>
  );
}
