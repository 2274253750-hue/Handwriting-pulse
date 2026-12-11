import { ERASER_WIDTH } from '../stalls/config';

export interface InkStyle {
  color: string;
  width: number;
}

export const DEFAULT_PEN: InkStyle = { color: '#23352f', width: 2.25 };
export const ERASER: InkStyle = { color: '#ffffff', width: ERASER_WIDTH };
