import {useEffect, useState} from 'react';
import {HStack, VStack} from '@astryxdesign/core/Layout';
import {Card} from '@astryxdesign/core/Card';
import {Heading, Text} from '@astryxdesign/core/Text';
import {Button} from '@astryxdesign/core/Button';
import {Badge} from '@astryxdesign/core/Badge';
import {Banner} from '@astryxdesign/core/Banner';
import {Divider} from '@astryxdesign/core/Divider';
import {Stepper, Step} from '@astryxdesign/core/Stepper';
import {api, rupees, trackOrder, type Cart, type PlacedOrder, type Preview} from './api';

export function PreviewCard({preview, isActive, isConfirming, onConfirm, onChange}: {
  preview: Preview; isActive: boolean; isConfirming: boolean; onConfirm: () => void; onChange: () => void;
}) {
  const c = preview.cart;
  return (
    <Card padding={4} style={{maxWidth: 440, width: '100%'}}>
      <VStack gap={3}>
        <HStack justify="between" vAlign="center">
          <Heading level={5}>Order preview</Heading>
          <Badge className={isActive ? 'coral-badge' : 'quiet-badge'} label={isActive ? 'Waiting for your yes' : 'Closed'} />
        </HStack>
        <Text color="secondary">{c.restaurant_name}</Text>
        <VStack gap={2}>
          {c.items.map((it, i) => (
            <HStack key={i} justify="between">
              <Text>{it.quantity} × {it.name}</Text>
              <Text>{rupees(it.line_total)}</Text>
            </HStack>
          ))}
        </VStack>
        <Divider />
        <HStack justify="between">
          <Text weight="semibold">Total</Text>
          <Text weight="semibold">{rupees(c.total)}</Text>
        </HStack>
        {c.eta_minutes != null && <Text color="secondary" size="sm">Arrives in about {c.eta_minutes} min</Text>}
        {preview.delivery_address && <Text color="secondary" size="sm">Delivering to {preview.delivery_address}</Text>}
        {preview.notes?.map((n, i) => <Banner key={i} status="warning" title={n} />)}
        {isActive && (
          <HStack gap={2}>
            <Button label={isConfirming ? 'Confirming...' : 'Confirm order'} variant="primary" isLoading={isConfirming} onClick={onConfirm} />
            <Button className="link-btn" label="Change something" variant="ghost" isDisabled={isConfirming} onClick={onChange} />
          </HStack>
        )}
      </VStack>
    </Card>
  );
}

const STAGES = ['PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED'];
const NAMES: Record<string, string> = {PLACED: 'Placed', ACCEPTED: 'Accepted', PREPARING: 'Cooking', OUT_FOR_DELIVERY: 'On the way', DELIVERED: 'Delivered'};

export function TrackCard({order}: {order: PlacedOrder}) {
  const [status, setStatus] = useState('PLACED');
  const [mins, setMins] = useState<number | undefined>();
  const [err, setErr] = useState('');

  useEffect(() => {
    const ctl = new AbortController();
    trackOrder(order.order_id, (o) => { setStatus(o.status); setMins(o.minutes_remaining); }, ctl.signal).catch(() => {});
    return () => ctl.abort();
  }, [order.order_id]);

  const cancel = async () => {
    setErr('');
    try { await api(`/api/orders/${order.order_id}/cancel`, {method: 'POST', body: {}}); setStatus('CANCELLED'); }
    catch (e: any) { setErr(e.message); }
  };
  const idx = Math.max(0, STAGES.indexOf(status));
  const cancellable = status === 'PLACED' || status === 'ACCEPTED';

  return (
    <Card padding={4} style={{maxWidth: 520, width: '100%'}}>
      <VStack gap={3}>
        <HStack justify="between" vAlign="center">
          <Heading level={5}>Order placed</Heading>
          <Badge className={status === 'DELIVERED' ? '' : status === 'CANCELLED' ? 'quiet-badge' : 'coral-badge'} label={status === 'CANCELLED' ? 'Cancelled' : NAMES[status] || status} variant={status === 'DELIVERED' ? 'success' : status === 'CANCELLED' ? 'error' : 'info'} />
        </HStack>
        <Text color="secondary">{order.restaurant_name} · {rupees(order.total)} · #{order.order_id.slice(0, 8)}</Text>
        {status === 'CANCELLED' ? (
          <Banner status="error" title="This order was cancelled" />
        ) : (
          <Stepper activeStep={status === 'DELIVERED' ? STAGES.length : idx} label="Order progress" horizontalOptions={{minimumStepWidth: 40, collapsedVariant: 'withLabel'}}>
            {STAGES.map((s, i) => <Step key={s} step={i} label={NAMES[s]} />)}
          </Stepper>
        )}
        {mins != null && status !== 'DELIVERED' && status !== 'CANCELLED' && <Text size="sm" color="secondary">About {mins} min to go</Text>}
        {err && <Banner status="error" title={err} />}
        {cancellable && <Button className="quiet-btn" label="Cancel order" variant="destructive" size="sm" onClick={cancel} />}
      </VStack>
    </Card>
  );
}

export function CartPanel({cart}: {cart: Cart | null}) {
  const empty = !cart || cart.items.length === 0;
  return (
    <VStack gap={3}>
      <Heading level={5}>Your cart</Heading>
      {empty ? (
        <Text color="secondary">Nothing here yet. Ask Genie for something tasty.</Text>
      ) : (
        <>
          <Text color="secondary">{cart!.restaurant_name}</Text>
          {cart!.items.map((it, i) => (
            <VStack key={i} gap={1}>
              <HStack justify="between">
                <Text>{it.quantity} × {it.name}</Text>
                <Text>{rupees(it.line_total)}</Text>
              </HStack>
              {it.safe && <Badge label="Safe for your profile" variant="success" />}
              {it.receipt?.map((r, j) => <Text key={j} size="sm" color="secondary">{r}</Text>)}
            </VStack>
          ))}
          <Divider />
          <HStack justify="between">
            <Text weight="semibold">Total</Text>
            <Text weight="semibold">{rupees(cart!.total)}</Text>
          </HStack>
          {cart!.eta_minutes != null && <Text size="sm" color="secondary">ETA about {cart!.eta_minutes} min</Text>}
          {cart!.over_budget && <Banner status="warning" title={`Over your budget of ${rupees(cart!.budget || 0)}`} />}
          {cart!.high_value && <Banner status="warning" title="High-value order: Genie will ask twice" />}
        </>
      )}
    </VStack>
  );
}
