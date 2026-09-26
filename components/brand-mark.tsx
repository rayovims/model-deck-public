import { MARK_BODY, MARK_COLORS, MARK_SIGNAL } from '@/lib/brand';
import { cn } from '@/lib/utils';

export function BrandMark({ className }: { className?: string }) {
  return (
    <svg
      className={cn('brand-mark', className)}
      viewBox="12 12 76 76"
      width="28"
      height="28"
      aria-hidden="true"
      focusable="false"
    >
      <path d={MARK_BODY} fill={MARK_COLORS.body} />
      <path d={MARK_SIGNAL} fill={MARK_COLORS.signal} />
    </svg>
  );
}
