/**
 * 主页欢迎区的品牌位置：欢迎语与吉祥物（Gateway S_08 第 3.3 节）。
 * 外观插件可以设置欢迎语、品牌和吉祥物。
 */

import {
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type CSSProperties,
  type ImgHTMLAttributes,
} from 'react';
import { useTranslation } from 'react-i18next';
import { useSplashGateOpen } from '../../features/webui/react/splashGateContext';
import { useContentActivity } from '../../features/webui/renderer/ContentActivity';
import beeFlyingIcon from '../../assets/bee-flying.webp';
import beeStaticIcon from '../../assets/bee-static.png';
import {
  DEFAULT_BRAND_NAME,
  parseColor,
  readableHighlight,
  useAppearancePart,
  useBrandIdentity,
  welcomeSuffix,
} from '../../features/webui';

export const BEE_ANIMATION_DURATION = 4536;

const THEME_ATTRIBUTES = ['data-theme', 'data-color-mode', 'data-webui-appearance', 'data-webui-surface'];
const WHITE: [number, number, number] = [255, 255, 255];

function subscribeTheme(listener: () => void): () => void {
  if (typeof MutationObserver === 'undefined' || typeof document === 'undefined') return () => undefined;
  const observer = new MutationObserver(listener);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: THEME_ATTRIBUTES });
  return () => observer.disconnect();
}

/** The page surface the welcome line sits on; it changes with the theme, colour mode and appearance. */
function pageBackground(): string {
  const root = document.documentElement;
  const value = getComputedStyle(root).getPropertyValue('--color-surface-page').trim();
  return value || (root.getAttribute('data-color-mode') === 'dark' ? '#111111' : '#ffffff');
}

/** Colour or two-stop gradient for the highlighted text, kept readable on the current page (Gateway S_08 section 3.3). */
function useHighlightStyle(highlight: readonly string[] | undefined): CSSProperties | undefined {
  const background = useSyncExternalStore(subscribeTheme, pageBackground, () => '#ffffff');
  return useMemo(() => {
    if (!highlight?.length) return undefined;
    const colors = readableHighlight(highlight, parseColor(background) ?? WHITE);
    if (colors.length === 1) return { color: colors[0] };
    if (colors.length !== 2) return undefined;
    return {
      backgroundImage: `linear-gradient(90deg, ${colors[0]}, ${colors[1]})`,
      WebkitBackgroundClip: 'text',
      backgroundClip: 'text',
      WebkitTextFillColor: 'transparent',
      color: 'transparent',
    };
  }, [highlight, background]);
}

/** The brand name and the per-mode welcome text; a page package may leave either of them empty. */
export function WelcomeHeading({ workMode }: { workMode: string }) {
  const { t, i18n } = useTranslation();
  const identity = useBrandIdentity();
  const welcome = useAppearancePart('welcome');
  const highlight = useHighlightStyle(welcome?.highlight);
  // The second half takes the same colour only when the package asks for the whole line.
  const suffixStyle = welcome?.highlightScope === 'line' ? highlight : undefined;
  const brand = identity?.name ?? DEFAULT_BRAND_NAME;
  const suffix = welcomeSuffix(welcome ?? undefined, workMode, i18n.language)
    ?? t(workMode === 'design' ? 'chat.welcomeSuffix.design' : 'chat.welcomeSuffix.work');
  if (brand === '' && suffix === '') return null;

  return (
    <>
      {brand !== '' && (
        <span className="chat-welcome__heading-highlight" data-testid="chat-panel-welcome-heading-brand"
          data-variant={highlight ? 'custom' : 'default'} style={highlight}>
          {brand}
        </span>
      )}
      {suffix !== '' && (
        <span
          data-testid="chat-panel-welcome-heading-suffix"
          data-variant={suffixStyle ? 'custom' : 'default'}
          style={suffixStyle}
        >
          {suffix}
        </span>
      )}
    </>
  );
}

// Decode the still before mounting the animation. Changing a playing image's src can replay its first frame.
function EntryMascot({
  imageProps,
  animation,
  still,
  duration,
}: {
  imageProps: Omit<ImgHTMLAttributes<HTMLImageElement>, 'onError'> & { onError?: () => void };
  animation: string;
  still: string;
  duration: number;
}) {
  const [phase, setPhase] = useState<'preparing' | 'loading' | 'playing' | 'done'>('preparing');
  const stillRef = useRef<HTMLImageElement>(null);

  async function prepareStill(image: HTMLImageElement) {
    try {
      await image.decode();
    } catch {
      if (stillRef.current === image) imageProps.onError?.();
      return;
    }
    if (stillRef.current === image) setPhase('loading');
  }

  useEffect(() => {
    if (phase !== 'playing') return;
    const timer = setTimeout(() => setPhase('done'), duration);
    return () => clearTimeout(timer);
  }, [phase, duration]);

  const finished = phase === 'done';
  return (
    <>
      {(phase === 'loading' || phase === 'playing') && (
        <img
          {...imageProps}
          src={animation}
          data-testid="chat-panel-welcome-banner"
          onLoad={() => setPhase('playing')}
        />
      )}
      <img
        {...imageProps}
        ref={stillRef}
        src={still}
        data-testid={finished ? 'chat-panel-welcome-banner' : 'chat-panel-welcome-banner-still'}
        style={finished ? undefined : { visibility: 'hidden' }}
        onLoad={(event) => void prepareStill(event.currentTarget)}
      />
    </>
  );
}

/** The home-page mascot: the host bee, or the appearance mascot part (Gateway S_08 section 3.3). */
export function WelcomeMascot({
  className,
  altText,
  onTrigger,
  onLeave,
}: {
  className: string;
  altText: string;
  onTrigger: () => void;
  onLeave: () => void;
}) {
  const [isPlaying, setIsPlaying] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // A package mascot replaces the bee; any image that fails to load brings the bee back (Gateway S_08 section 3.3).
  const mascot = useAppearancePart('mascot');
  const [failedMascot, setFailedMascot] = useState<string | null>(null);
  const custom = mascot && failedMascot !== mascot.src ? mascot : null;
  const hoverMs = custom ? (custom.hoverMs ?? 0) : BEE_ANIMATION_DURATION;

  const gateOpen = useSplashGateOpen();
  const contentActive = useContentActivity();
  const welcomeVisible = gateOpen && contentActive;
  const playOn = custom?.playOn ?? 'hover';
  function playOnHover() {
    if (timerRef.current !== null) clearTimeout(timerRef.current);
    if (hoverMs <= 0) return;
    setIsPlaying(true);
    timerRef.current = setTimeout(() => {
      setIsPlaying(false);
      timerRef.current = null;
    }, hoverMs);
  }

  useEffect(() => {
    setIsPlaying(false);
    return () => {
      if (timerRef.current !== null) clearTimeout(timerRef.current);
      timerRef.current = null;
    };
  }, [welcomeVisible, playOn, hoverMs, custom?.src, custom?.hoverSrc]);

  const imageProps = {
    className: custom ? `${className} chat-welcome__banner--mascot` : className,
    alt: altText,
    'data-variant': custom ? 'custom' : 'default',
    onMouseEnter: () => {
      onTrigger();
      if (playOn === 'hover') playOnHover();
    },
    onMouseLeave: onLeave,
    onError: custom ? () => setFailedMascot(custom.src) : undefined,
  };
  if (welcomeVisible && playOn === 'enter' && custom?.hoverSrc && custom.hoverSrc !== custom.src) {
    return (
      <EntryMascot
        key={JSON.stringify([custom.src, custom.hoverSrc, hoverMs])}
        imageProps={imageProps}
        animation={custom.hoverSrc}
        still={custom.src}
        duration={hoverMs}
      />
    );
  }

  const still = custom?.src ?? beeStaticIcon;
  const animation = custom ? custom.hoverSrc : beeFlyingIcon;
  const src = isPlaying && animation ? animation : still;
  return <img key={custom?.src} {...imageProps} src={src} data-testid="chat-panel-welcome-banner" />;
}
