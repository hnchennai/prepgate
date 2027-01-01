import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

// shadcn/ui button, with the variants DESIGN.md section 4 allows:
// one primary per screen (accent), secondary is outline, destructive is outline in fail, never filled.
const buttonVariants = cva(
  "inline-flex h-9 shrink-0 items-center justify-center gap-2 whitespace-nowrap rounded-md border px-4 text-body font-medium leading-none transition-colors duration-150 ease-out focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:opacity-40 [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        primary: "border-accent bg-accent text-white hover:bg-accent-hover disabled:hover:bg-accent",
        secondary: "border-field-border bg-surface text-ink hover:bg-paper disabled:hover:bg-surface",
        destructive: "border-fail bg-surface text-fail hover:bg-fail-soft disabled:hover:bg-surface",
      },
      size: {
        default: "h-9 px-4",
        small: "h-8 px-3 text-caption",
      },
    },
    defaultVariants: { variant: "secondary", size: "default" },
  },
);

export type ButtonProps = ComponentProps<"button"> & VariantProps<typeof buttonVariants> & { asChild?: boolean };

export function Button({ className, variant, size, asChild = false, ...props }: ButtonProps) {
  const Comp = asChild ? Slot : "button";
  return <Comp data-slot="button" className={cn(buttonVariants({ variant, size }), className)} {...props} />;
}

export { buttonVariants };
