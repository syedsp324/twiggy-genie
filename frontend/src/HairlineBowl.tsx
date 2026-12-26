import {useEffect, useRef, useState} from 'react';
import {VStack} from '@astryxdesign/core/Layout';

// Resolve any CSS colour (var(), light-dark(), oklch...) to [r,g,b] using a canvas pixel.
function rgbOf(css: string): [number, number, number] {
  const c = document.createElement('canvas'); c.width = c.height = 1;
  const x = c.getContext('2d', {willReadFrequently: true})!;
  x.clearRect(0, 0, 1, 1); x.fillStyle = css; x.fillRect(0, 0, 1, 1);
  const d = x.getImageData(0, 0, 1, 1).data;
  return [d[0], d[1], d[2]];
}
const hex = (c: number[]) => c.map((v) => Math.round(v).toString(16).padStart(2, '0')).join('');
const mix = (a: number[], b: number[], t: number) => a.map((v, i) => v + (b[i] - v) * t);

// The Hairline "bowl" figure, themed to whatever surface it sits on.
// plate = the surface colour (the kernel paints solids in it), ink = text colour, hi = brand orange.
export function HairlineBowl({surface = 'var(--color-background-card)', play = false}: {surface?: string; play?: boolean}) {
  const ref = useRef<HTMLElement>(null);
  const [src, setSrc] = useState<string | null>(null);

  useEffect(() => {
    const build = () => {
      const el = ref.current; if (!el) return;
      const cs = getComputedStyle(el);
      const plate = rgbOf(cs.backgroundColor), ink = rgbOf(cs.color);
      const dark = plate[0] + plate[1] + plate[2] < 384;
      const q = new URLSearchParams({
        plate: hex(plate), hi: dark ? 'ff8a3d' : 'e8590c',
        edge: hex(mix(plate, ink, 0.55)), mid: hex(mix(plate, ink, 0.32)), lo: hex(mix(plate, ink, 0.14)),
      });
      if (play) q.set('play', '1');
      setSrc('/bowl.html?' + q);
    };
    build();
    const mq = matchMedia('(prefers-color-scheme: dark)');
    mq.addEventListener('change', build);
    return () => mq.removeEventListener('change', build);
  }, [surface, play]);

  return (
    <VStack ref={ref} style={{background: surface, color: 'var(--color-text-primary)', width: '100%', aspectRatio: '5 / 4'}}>
      {src && <iframe title="A steaming bowl of food" src={src} className="bowl-frame" />}
    </VStack>
  );
}
