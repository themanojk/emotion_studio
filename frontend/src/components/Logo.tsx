import { cn } from "@/lib/utils";

type Props = { className?: string };

/** The studio mark: a short waveform whose middle bars curve into a smile. */
export function Logo({ className }: Props) {
  return (
    <svg aria-hidden viewBox="0 0 32 32" className={cn("size-8 shrink-0", className)}>
      <rect width="32" height="32" rx="9" className="fill-primary" />
      <g className="stroke-primary-foreground" strokeWidth="2.4" strokeLinecap="round" fill="none">
        <path d="M8 13v6" />
        <path d="M24 13v6" />
        <path d="M12 9.5v4" />
        <path d="M20 9.5v4" />
        <path d="M11.5 19.5c1.2 2 2.7 3 4.5 3s3.3-1 4.5-3" />
      </g>
    </svg>
  );
}
