import {useCallback, useEffect, useRef, useState} from 'react';
import {HStack, VStack} from '@astryxdesign/core/Layout';
import {Text, Heading} from '@astryxdesign/core/Text';
import {Button} from '@astryxdesign/core/Button';
import {Badge} from '@astryxdesign/core/Badge';
import {Switch} from '@astryxdesign/core/Switch';
import {Selector} from '@astryxdesign/core/Selector';
import {Drawer} from '@astryxdesign/core/Drawer';
import {Markdown} from '@astryxdesign/core/Markdown';
import {Avatar} from '@astryxdesign/core/Avatar';
import {Card} from '@astryxdesign/core/Card';
import {Token} from '@astryxdesign/core/Token';
import {useToast} from '@astryxdesign/core/Toast';
import {
  ChatComposer, ChatComposerInput, ChatDictationButton, ChatLayout, ChatMessage, ChatMessageBubble,
  ChatMessageList, ChatToolCalls, useSpeechRecognition,
} from '@astryxdesign/core/Chat';
import {api, streamChat, rupees, type Cart, type ChatEvent, type Greeting, type PlacedOrder, type Preview, type Profile} from './api';
import {CartPanel, PreviewCard, TrackCard} from './Cards';
import {HairlineBowl} from './HairlineBowl';

type Call = {key: string; name: string; target?: string; status: 'running' | 'complete' | 'error'; errorMessage?: string; resultDetail?: string};
type Msg = {id: number; role: 'user' | 'assistant'; text: string; calls: Call[]; preview?: Preview; order?: PlacedOrder};

const PHASES: Record<string, string> = {BROWSING: 'Browsing', CART_BUILDING: 'Building cart', PREVIEWED: 'Awaiting confirmation', CONFIRMED: 'Confirmed', ORDERED: 'Ordered'};
const LANGS = [{value: 'en-IN', label: 'English'}, {value: 'hi-IN', label: 'हिन्दी'}];

function target(args: any): string {
  if (!args || typeof args !== 'object') return '';
  return Object.entries(args).filter(([k]) => !/token|ack/i.test(k)).map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : v}`).join(', ').slice(0, 80);
}

export function Genie({profile, onLogout}: {profile: Profile; onLogout: () => void}) {
  const toast = useToast();
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [phase, setPhase] = useState('BROWSING');
  const [cart, setCart] = useState<Cart | null>(null);
  const [greeting, setGreeting] = useState<Greeting | null>(null);
  const [cartOpen, setCartOpen] = useState(false);
  const [queue, setQueue] = useState<string[]>([]);
  const [speak, setSpeak] = useState(false);
  const [lang, setLang] = useState('en-IN');
  const convo = useRef<string | null>(null);
  const busyRef = useRef(false);
  const queueRef = useRef<string[]>([]);
  const idRef = useRef(1);
  const speakRef = useRef(false);
  speakRef.current = speak;

  const refreshCart = useCallback(() => { api<Cart>('/api/cart').then(setCart).catch(() => {}); }, []);
  useEffect(() => { refreshCart(); api<Greeting>('/api/greeting').then(setGreeting).catch(() => {}); }, [refreshCart]);

  // Microphone: browser speech recognition fills the composer; the person still presses send.
  const dictation = useSpeechRecognition({
    lang,
    continuous: false,
    interimResults: false,
    onResult: (t) => setInput((v) => (v ? v + ' ' : '') + t),
    onError: (e) => toast({body: e.error === 'not-allowed' ? 'Microphone permission was blocked. Allow it in the browser address bar.' : `Voice input failed (${e.error}).`, uniqueID: 'mic'}),
  });

  const say = (text: string) => {
    if (!speakRef.current || !('speechSynthesis' in window) || !text) return;
    const u = new SpeechSynthesisUtterance(text.replace(/[*_`#]/g, ''));
    u.lang = /[\u0900-\u097F]/.test(text) ? 'hi-IN' : 'en-IN';
    speechSynthesis.cancel(); speechSynthesis.speak(u);
  };

  const patchLast = (fn: (m: Msg) => Msg) => setMsgs((all) => all.map((m, i) => (i === all.length - 1 ? fn(m) : m)));

  const send = useCallback(async (text: string) => {
    text = text.trim();
    if (!text) return;
    if (busyRef.current) { queueRef.current = [...queueRef.current, text]; setQueue(queueRef.current); return; }
    busyRef.current = true; setBusy(true);
    setMsgs((all) => [...all, {id: idRef.current++, role: 'user', text, calls: []}, {id: idRef.current++, role: 'assistant', text: '', calls: []}]);
    let reply = '';
    let afterTool = false;
    const onEvent = (e: ChatEvent) => {
      switch (e.type) {
        case 'start': convo.current = e.conversation_id; setPhase(e.phase); break;
        case 'token': { const t = (afterTool && reply ? '\n\n' : '') + e.text; afterTool = false; reply += t; patchLast((m) => ({...m, text: m.text + t})); break; }
        case 'tool_call': afterTool = true; patchLast((m) => ({...m, calls: [...m.calls, {key: e.id, name: e.name, target: target(e.args), status: 'running'}]})); break;
        case 'tool_result': patchLast((m) => ({...m, calls: m.calls.map((c) => c.key === e.id ? {...c, status: e.ok ? 'complete' : 'error', errorMessage: e.ok ? undefined : e.summary || e.code, resultDetail: e.summary} : c)})); break;
        case 'cart_changed': refreshCart(); break;
        case 'phase': setPhase(e.phase); break;
        case 'preview': setMsgs((all) => all.map((m, i) => ({...m, preview: i === all.length - 1 ? e.preview : m.preview ? {...m.preview, expires_in_seconds: -1} : undefined}))); break;
        case 'order': setMsgs((all) => all.map((m, i) => ({...m, preview: m.preview ? {...m.preview, expires_in_seconds: -1} : undefined, order: i === all.length - 1 ? e.order : m.order}))); refreshCart(); break;
        case 'error': patchLast((m) => ({...m, text: m.text || e.message})); break;
        case 'done': setPhase(e.phase); break;
      }
    };
    try { await streamChat(text, convo.current, onEvent); }
    catch (err: any) { patchLast((m) => ({...m, text: m.text || `Genie hit a problem: ${err.message}`})); }
    finally {
      busyRef.current = false; setBusy(false); refreshCart(); say(reply);
      const next = queueRef.current[0];
      if (next) { queueRef.current = queueRef.current.slice(1); setQueue(queueRef.current); setTimeout(() => send(next), 0); }
    }
  }, [refreshCart]);

  const submit = (v: string) => { setInput(''); send(v); };
  const confirming = queue.includes('yes');
  const suggestions = [...(greeting?.usual || []).slice(0, 1).map((u) => `Your usual: ${u.dish} from ${u.restaurant}`), ...(greeting?.suggestions || [])].slice(0, 5);
  const empty = msgs.length === 0;

  const cartCount = cart?.items.reduce((n, i) => n + i.quantity, 0) || 0;

  const welcome = (
    <VStack gap={4} hAlign="center" style={{maxWidth: 520, padding: 'var(--spacing-4)', paddingBottom: 'var(--spacing-12)'}}>
      <Card padding={0} style={{width: '100%', maxWidth: 300, overflow: 'hidden'}}><HairlineBowl /></Card>
      <Heading level={2}>{greeting?.meal ? `Hi ${profile.name.split(' ')[0]}, ready for ${greeting.meal}?` : `Hi ${profile.name.split(' ')[0]}`}</Heading>
      <Text color="secondary" style={{textAlign: "center"}}>What are you in the mood for? I know you eat {profile.diet}{profile.allergens.length ? ` and avoid ${profile.allergens.join(', ').replace('_', ' ')}` : ''}, with a budget around {rupees(profile.budget)}.</Text>
      <HStack gap={2} wrap="wrap" hAlign="center">
        {suggestions.map((s) => <Token key={s} label={s} onClick={() => send(s)} />)}
      </HStack>
    </VStack>
  );

  return (
    <HStack className="genie-shell" style={{height: '100dvh'}}>
      <VStack style={{flex: 1, minWidth: 0}}>
        <HStack className="genie-header" justify="between" vAlign="center" padding={3} gap={3}>
          <HStack gap={2} vAlign="center">
            <span className="logo-mark" aria-hidden="true">T</span>
            <Heading level={5}>Twiggy Genie</Heading>
            <Badge className="phase-badge" label={PHASES[phase] || phase} variant={phase === 'PREVIEWED' ? 'warning' : phase === 'ORDERED' ? 'success' : 'info'} />
          </HStack>
          <HStack gap={2} vAlign="center">
            <Button className="cart-toggle" label={`Cart${cartCount ? ` (${cartCount})` : ''}`} variant="secondary" size="sm" onClick={() => setCartOpen(true)} />
            <Button label="Log out" variant="ghost" size="sm" onClick={onLogout} />
          </HStack>
        </HStack>
        <ChatLayout
          density="spacious"
                    composer={
            <ChatComposer
              value={input}
              onChange={setInput}
              onSubmit={submit}
              placeholder={queue.length ? 'Queued — will send when Genie finishes' : 'Ask for a dish, a budget, a change...'}
              input={<ChatComposerInput />}
              isStopShown={false}
              footerActions={
                <HStack gap={3} vAlign="center">
                  <ChatDictationButton dictation={dictation} size="sm" label="Speak your order" />
                  <Selector label="Voice language" isLabelHidden value={lang} onChange={(v: string | null) => setLang(v || 'en-IN')} options={LANGS} size="sm" />
                  <Switch label="Read replies aloud" value={speak} onChange={setSpeak} />
                </HStack>
              }
            />
          }>
          <ChatMessageList isStreaming={busy} emptyState={empty ? welcome : undefined}>
            {msgs.map((m, idx) => (
              <ChatMessage key={m.id} sender={m.role} avatar={m.role === 'assistant' ? <Avatar name="Genie" size="md" /> : undefined}>
                {m.calls.length > 0 && <ChatToolCalls calls={m.calls} label="Genie used tools" />}
                {m.text && <ChatMessageBubble variant={m.role === 'assistant' ? 'ghost' : 'filled'}>
                  {m.role === 'assistant' ? <Markdown>{m.text}</Markdown> : m.text}
                </ChatMessageBubble>}
                {m.role === 'assistant' && !m.text && !m.calls.length && busy && idx === msgs.length - 1 && <Text color="secondary">Thinking...</Text>}
                {m.preview && (
                  <PreviewCard preview={m.preview} isActive={m.preview.expires_in_seconds !== -1 && !m.order} isConfirming={confirming}
                    onConfirm={() => send('yes')} onChange={() => setInput('Change ')} />
                )}
                {m.order && <TrackCard order={m.order} />}
              </ChatMessage>
            ))}
          </ChatMessageList>
        </ChatLayout>
      </VStack>

      <VStack className="cart-aside" gap={4} padding={4} style={{width: 340, flexShrink: 0, overflowY: 'auto'}}>
        <CartPanel cart={cart} />
        <Card padding={3} variant="muted">
          <VStack gap={1}>
            <Text weight="semibold">{profile.name}</Text>
            <Text size="sm" color="secondary">{profile.city} · {profile.diet} · budget {rupees(profile.budget)}</Text>
            {profile.allergens.length > 0 && <Text size="sm" color="secondary">Avoids: {profile.allergens.join(', ').replace('_', ' ')}</Text>}
          </VStack>
        </Card>
      </VStack>

      <Drawer isOpen={cartOpen} onOpenChange={setCartOpen} side="end" label="Your cart" width={360} padding={4}>
        <CartPanel cart={cart} />
      </Drawer>
    </HStack>
  );
}
