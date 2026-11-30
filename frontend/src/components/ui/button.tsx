import React from "react";
import { cn } from "@/lib/utils";

const VARIANT_CLASSES = {
  default: "bg-primary text-white hover:bg-primary-hover shadow-lg shadow-primary/25",
  secondary: "bg-surface-hover text-foreground border border-border hover:bg-border/50",
  ghost: "hover:bg-surface-hover text-muted hover:text-foreground",
  destructive: "bg-red-600 text-white hover:bg-red-700",
} as const;

const SIZE_CLASSES = {
  default: "h-10 px-4 py-2",
  sm: "h-8 rounded-md px-3 text-xs",
  lg: "h-12 rounded-xl px-6",
  icon: "h-10 w-10",
} as const;

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: keyof typeof VARIANT_CLASSES;
  size?: keyof typeof SIZE_CLASSES;
  asChild?: boolean;
}

export function Button({
  className,
  variant = "default",
  size = "default",
  asChild = false,
  children,
  ...props
}: ButtonProps) {
  const classes = cn(
    "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-lg text-sm font-medium transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary disabled:pointer-events-none disabled:opacity-50 cursor-pointer",
    VARIANT_CLASSES[variant],
    SIZE_CLASSES[size],
    className
  );

  if (asChild && React.isValidElement<{ className?: string }>(children)) {
    return React.cloneElement(children, {
      ...props,
      className: cn(classes, children.props.className),
    } as any);
  }

  return (
    <button className={classes} {...props}>
      {children}
    </button>
  );
}
