import { Button as ButtonPrimitive } from '@base-ui/react/button';
import { cva, type VariantProps } from 'class-variance-authority';

import { cn } from '@/lib/utils';

const buttonVariants = cva('button', {
  variants: {
    variant: {
      default: 'button-default',
      outline: 'button-outline',
      secondary: 'button-secondary',
      ghost: 'button-ghost',
      destructive: 'button-destructive',
      link: 'button-link',
      key: 'button-key',
    },
    size: {
      default: '',
      xs: 'button-xs',
      sm: 'button-sm',
      lg: 'button-lg',
      icon: 'button-icon',
      'icon-xs': 'button-icon-xs',
      'icon-sm': 'button-icon-sm',
      'icon-lg': 'button-icon-lg',
    },
  },
  defaultVariants: {
    variant: 'default',
    size: 'default',
  },
});

function Button({
  className,
  variant = 'default',
  size = 'default',
  ...props
}: ButtonPrimitive.Props & VariantProps<typeof buttonVariants>) {
  return (
    <ButtonPrimitive
      data-slot="button"
      className={cn(buttonVariants({ variant, size, className }))}
      {...props}
    />
  );
}

export { Button, buttonVariants };
