import { MARK_COLORS, MARK_DECK, MARK_LOADED } from '@/lib/brand';
import { cn } from '@/lib/utils';

export function BrandMark({ className }: { className?: string }) {
  return (
    <svg
      className={cn('brand-mark', className)}
      viewBox="0 0 100 100"
      width="28"
      height="28"
      aria-hidden="true"
      focusable="false"
    >
      <path d={MARK_DECK} fill={MARK_COLORS.deck} />
      <path d={MARK_LOADED} fill={MARK_COLORS.loaded} fillRule="evenodd" />
    </svg>
  );
}
