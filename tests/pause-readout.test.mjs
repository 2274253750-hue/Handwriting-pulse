import assert from 'node:assert/strict';
import test from 'node:test';
import { PauseReadout } from '../src/ui/pauseReadout.ts';

test('a classroom tap starts at zero before any stroke, then a stroke starts a new gap', () => {
  let now = 8000;
  const clock = new PauseReadout(() => now);
  clock.startClassroom();
  assert.equal(clock.seconds, 0);
  now += 999;
  assert.equal(clock.seconds, 0);
  now += 1;
  assert.equal(clock.seconds, 1);
  now += 1000;
  assert.equal(clock.seconds, 2);
  clock.update(40, 905);
  assert.equal(clock.seconds, 0);
  assert.equal(clock.waitingForInk, false);
  clock.update(1030, 905);
  assert.equal(clock.seconds, 1);
});

test('rejoining starts fresh even if an earlier pause was held or stale samples arrive', () => {
  let now = 10000;
  const clock = new PauseReadout(() => now);
  clock.update(7200, 200);
  clock.togglePause();
  clock.startClassroom();
  assert.equal(clock.paused, false);
  assert.equal(clock.seconds, 0);
  now += 1100;
  clock.update(8300, 200);
  clock.update(7200, 250);
  assert.equal(clock.seconds, 1);
  assert.equal(clock.waitingForInk, true);
  clock.endClassroom();
  clock.startClassroom();
  assert.equal(clock.seconds, 0);
});

test('pause, resume, reset and cancel work during the initial classroom gap', () => {
  let now = 1500;
  const clock = new PauseReadout(() => now);
  clock.startClassroom();
  now += 1750;
  clock.togglePause();
  now += 4000;
  assert.equal(clock.seconds, 1);
  clock.togglePause();
  now += 250;
  assert.equal(clock.seconds, 2);
  clock.reset();
  assert.equal(clock.seconds, 0);
  now += 1000;
  assert.equal(clock.seconds, 1);
  clock.endClassroom();
  now += 3000;
  assert.equal(clock.seconds, 0);
  assert.equal(clock.waitingForInk, false);
});

test('resuming carries the partial second and excludes the time on hold', () => {
  const clock = new PauseReadout();
  clock.update(1750, 81);
  clock.togglePause();
  clock.update(8750, 81);
  assert.equal(clock.seconds, 1);
  clock.togglePause();
  clock.update(9000, 81);
  assert.equal(clock.seconds, 2);
});

test('reset keeps the current mode both before and after the first stroke', () => {
  const clock = new PauseReadout();
  clock.togglePause();
  clock.reset();
  assert.equal(clock.seconds, 0);
  assert.equal(clock.paused, true);
  clock.togglePause();
  clock.update(4020, 65);
  clock.reset();
  clock.update(5020, 65);
  assert.equal(clock.seconds, 1);
  clock.togglePause();
  clock.reset();
  clock.update(12020, 65);
  assert.equal(clock.seconds, 0);
  clock.togglePause();
  clock.update(13020, 65);
  assert.equal(clock.seconds, 1);
});

test('a stroke during a hold leaves the display frozen and starts a fresh gap on resume', () => {
  const clock = new PauseReadout();
  clock.update(5000, 35);
  clock.togglePause();
  clock.update(5100, 6000);
  assert.equal(clock.seconds, 5);
  clock.togglePause();
  assert.equal(clock.seconds, 0);
  clock.update(6100, 6000);
  assert.equal(clock.seconds, 1);
  clock.update(80, 13000);
  assert.equal(clock.seconds, 0);
  clock.update(1080, 13000);
  assert.equal(clock.seconds, 1);
});
