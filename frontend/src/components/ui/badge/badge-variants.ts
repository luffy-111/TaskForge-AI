import { cva, type VariantProps } from 'class-variance-authority'

export const badgeVariants = cva(
  'inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-0.5 text-xs font-medium transition-colors',
  {
    variants: {
      variant: {
        default: 'border-transparent bg-primary text-primary-foreground',
        secondary: 'border-transparent bg-secondary text-secondary-foreground',
        outline: 'border-border text-foreground',
        success: 'border-success/25 bg-success/10 text-success dark:text-emerald-300',
        warning: 'border-warning/30 bg-warning/10 text-amber-700 dark:text-amber-300',
        info: 'border-info/25 bg-info/10 text-info dark:text-sky-300',
        destructive: 'border-destructive/25 bg-destructive/10 text-destructive dark:text-rose-300',
        muted: 'border-border bg-muted text-muted-foreground',
      },
    },
    defaultVariants: {
      variant: 'default',
    },
  },
)

export type BadgeVariants = VariantProps<typeof badgeVariants>
