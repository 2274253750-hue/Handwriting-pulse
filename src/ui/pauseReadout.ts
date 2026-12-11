// The classroom clock covers the initial wait; subsequent gaps come from canvas samples.
export class PauseReadout {
  private touch = -1;
  private rawMs = 0;
  private offsetMs = 0;
  private held: { ms: number; touch: number } | null = null;
  private enteredAt: number | null = null;

  private readonly now: () => number;

  constructor(now: () => number = () => performance.now()) { this.now = now; }

  startClassroom() {
    this.enteredAt = this.now();
    this.offsetMs = 0;
    this.held = null;
  }

  endClassroom() {
    if (this.enteredAt === null) return;
    this.enteredAt = null;
    this.reset();
  }

  private get elapsedMs() {
    return this.enteredAt === null ? this.rawMs : this.now() - this.enteredAt;
  }

  update(rawMs: number, lastTouch: number) {
    this.rawMs = rawMs;
    if (this.enteredAt !== null) {
      // Samples from a stroke before entry can still arrive while the class is opening.
      if (lastTouch === this.touch || rawMs > this.elapsedMs) {
        this.touch = lastTouch;
        if (this.held) this.held.touch = lastTouch;
        return;
      }
      this.enteredAt = null;
    }
    if (lastTouch !== this.touch) this.offsetMs = 0;
    this.touch = lastTouch;
  }

  get paused() { return this.held !== null; }
  get waitingForInk() { return this.enteredAt !== null; }

  get seconds() {
    return Math.floor((this.held?.ms ?? (this.elapsedMs - this.offsetMs)) / 1000);
  }

  togglePause() {
    if (this.held) {
      // Writing while paused ends the old gap. Start a fresh count on resume.
      const carryMs = this.held.touch === this.touch ? this.held.ms : 0;
      this.offsetMs = this.elapsedMs - carryMs;
      this.held = null;
    } else {
      this.held = { ms: this.elapsedMs - this.offsetMs, touch: this.touch };
    }
  }

  reset() {
    this.offsetMs = this.elapsedMs;
    if (this.held) this.held = { ms: 0, touch: this.touch };
  }
}
