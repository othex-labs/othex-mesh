'use client';

import * as React from 'react';
import * as SheetPrimitive from '@radix-ui/react-dialog';
import { cva, type VariantProps } from 'class-variance-authority';
import { X } from 'lucide-react';

import { cn } from '@/lib/utils';
import { useBackClosesLayer } from './dialog';

function BackCloses() {
  useBackClosesLayer(); // Othex: the back button closes the sheet
  return null;
}

const Sheet = SheetPrimitive.Root;

const SheetTrigger = SheetPrimitive.Trigger;

const SheetClose = SheetPrimitive.Close;

const SheetPortal = SheetPrimitive.Portal;

const SheetOverlay = React.forwardRef<
  React.ElementRef<typeof SheetPrimitive.Overlay>,
  React.ComponentPropsWithoutRef<typeof SheetPrimitive.Overlay>
>(({ className, ...props }, ref) => (
  <SheetPrimitive.Overlay
    className={cn(
      'fixed inset-0 z-50 bg-overlay/80 data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0',
      className
    )}
    {...props}
    ref={ref}
  />
));
SheetOverlay.displayName = SheetPrimitive.Overlay.displayName;

const sheetVariants = cva(
  'fixed z-50 gap-4 bg-background p-6 shadow-lg transition ease-in-out data-[state=closed]:duration-300 data-[state=open]:duration-500 data-[state=open]:animate-in data-[state=closed]:animate-out',
  {
    variants: {
      side: {
        top: 'inset-x-0 top-0 border-b data-[state=closed]:slide-out-to-top data-[state=open]:slide-in-from-top',
        bottom:
          'inset-x-0 bottom-0 border-t data-[state=closed]:slide-out-to-bottom data-[state=open]:slide-in-from-bottom',
        left: 'inset-y-0 left-0 h-full w-3/4 border-r data-[state=closed]:slide-out-to-left data-[state=open]:slide-in-from-left sm:max-w-sm',
        right:
          'inset-y-0 right-0 h-full w-3/4 border-l data-[state=closed]:slide-out-to-right data-[state=open]:slide-in-from-right sm:max-w-sm',
      },
    },
    defaultVariants: {
      side: 'right',
    },
  }
);

interface SheetContentProps
  extends
    React.ComponentPropsWithoutRef<typeof SheetPrimitive.Content>,
    VariantProps<typeof sheetVariants> {
  hideCloseButton?: boolean;
}

// Safe-area insets for each sheet side. Sheets are position:fixed and escape
// body padding, so without this they render under the iOS status bar/home
// indicator when the app is installed as a PWA.
//
// NOTE: these inline styles override the matching sides of any padding class
// (the `p-6` default, or a consumer's `pb-4`). Othex 1.2.0: a sheet that wants
// space on top of the safe area sets it with a class on its own side variable,
// e.g. `[--sheet-pad-bottom:1rem]`, and gets 1rem plus the safe area. A plain
// `pb-*` class on such a side would lose to the inline style.
type SheetSide = Exclude<VariantProps<typeof sheetVariants>['side'], null | undefined>;

/** Safe area plus the sheet's own `--sheet-pad-<edge>` (0 when unset). */
function safePad(edge: 'top' | 'bottom' | 'left' | 'right'): string {
  return `calc(var(--sheet-pad-${edge}, 0px) + var(--safe-area-${edge}))`;
}

export const sheetSafeAreaStyles: Record<SheetSide, React.CSSProperties> = {
  top: {
    paddingTop: safePad('top'),
    paddingLeft: safePad('left'),
    paddingRight: safePad('right'),
  },
  bottom: {
    paddingBottom: safePad('bottom'),
    paddingLeft: safePad('left'),
    paddingRight: safePad('right'),
  },
  left: {
    paddingTop: safePad('top'),
    paddingLeft: safePad('left'),
    paddingBottom: safePad('bottom'),
  },
  right: {
    paddingTop: safePad('top'),
    paddingRight: safePad('right'),
    paddingBottom: safePad('bottom'),
  },
};

const SheetContent = React.forwardRef<
  React.ElementRef<typeof SheetPrimitive.Content>,
  SheetContentProps
>(({ side = 'right', className, children, hideCloseButton = false, style, ...props }, ref) => (
  <SheetPortal>
    <SheetOverlay />
    <SheetPrimitive.Content
      ref={ref}
      className={cn(sheetVariants({ side }), className)}
      style={{ ...sheetSafeAreaStyles[side as SheetSide], ...style }}
      {...props}
    >
      <BackCloses />
      {!hideCloseButton && (
        <SheetPrimitive.Close
          // Absolute positioning is measured from the containing block's
          // padding edge, so the safe-area padding on SheetContent does not
          // push this button down. We offset `top` by safe-area-top manually
          // for sheets that pin to the viewport top (top/left/right). Bottom
          // sheets start mid-viewport, so no adjustment is needed there.
          // Othex 1.2.0: 8px in from both edges, so the focus ring stays clear.
          style={
            side === 'bottom'
              ? undefined
              : {
                  top: 'calc(var(--safe-area-top) + 0.5rem)',
                  right: 'calc(var(--safe-area-right) + 0.5rem)',
                }
          }
          className="absolute right-2 top-2 inline-flex h-11 min-h-[44px] w-11 min-w-[44px] items-center justify-center rounded-[10px] text-muted-foreground opacity-80 ring-offset-background transition-opacity hover:opacity-100 focus:outline-none focus:ring-2 focus:ring-ring disabled:pointer-events-none"
        >
          <X className="h-5 w-5" aria-hidden="true" />
          <span className="sr-only">Close</span>
        </SheetPrimitive.Close>
      )}
      {children}
    </SheetPrimitive.Content>
  </SheetPortal>
));
SheetContent.displayName = SheetPrimitive.Content.displayName;

const SheetHeader = ({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) => (
  <div className={cn('flex flex-col space-y-2 text-center sm:text-left', className)} {...props} />
);
SheetHeader.displayName = 'SheetHeader';

const SheetFooter = ({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) => (
  <div
    className={cn('flex flex-col-reverse sm:flex-row sm:justify-end sm:space-x-2', className)}
    {...props}
  />
);
SheetFooter.displayName = 'SheetFooter';

const SheetTitle = React.forwardRef<
  React.ElementRef<typeof SheetPrimitive.Title>,
  React.ComponentPropsWithoutRef<typeof SheetPrimitive.Title>
>(({ className, ...props }, ref) => (
  <SheetPrimitive.Title
    ref={ref}
    className={cn('text-lg font-medium text-foreground', className)}
    {...props}
  />
));
SheetTitle.displayName = SheetPrimitive.Title.displayName;

const SheetDescription = React.forwardRef<
  React.ElementRef<typeof SheetPrimitive.Description>,
  React.ComponentPropsWithoutRef<typeof SheetPrimitive.Description>
>(({ className, ...props }, ref) => (
  <SheetPrimitive.Description
    ref={ref}
    className={cn('text-sm text-muted-foreground', className)}
    {...props}
  />
));
SheetDescription.displayName = SheetPrimitive.Description.displayName;

export {
  Sheet,
  SheetPortal,
  SheetOverlay,
  SheetTrigger,
  SheetClose,
  SheetContent,
  SheetHeader,
  SheetFooter,
  SheetTitle,
  SheetDescription,
};
