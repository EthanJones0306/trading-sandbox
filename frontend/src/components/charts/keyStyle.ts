import type { CSSProperties } from "react";

/** Inline style that hands a series colour to a legend/tooltip key (`var(--key)` in CSS). */
export const keyStyle = (color: string) => ({ "--key": color }) as CSSProperties;
