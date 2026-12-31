/*
 * Tests of the backlog and of undoing the volume slider in src/podtap.c (see
 * KEEPING UP and THE VOLUME SLIDER there), without a Mac and
 * without waiting: time is counted, not passed, so hours take seconds.
 *
 * tests/test_podtap.py compiles and runs this. It exits 0 if all is well, and
 * otherwise says what was wrong.
 *
 *   backlog --live <state> <fifo>
 *
 * instead records that tone in real time through the real writer thread, until
 * killed, for the test to read from the pipe.
 */
#define TEST_BACKLOG
#define main podtap_main
#include "../src/podtap.c"
#undef main

static int failures;

static void expect(int good, const char *what, double value)
{
  printf("%s %-58s %g\n", good ? "ok  " : "FAIL", what, value);
  failures += !good;
}

static uint64_t recorded; // Frames so far

// Record n frames of a 440 Hz tone at a quarter of full level. Left is in step
// with right but upside down, so swapped or half frames would show.
static void record(int n)
{
  static int16_t tone[RATE]; // One second, worked out once
  int16_t in[BLOCK * CHANNELS];
  for (int i = 0; recorded == 0 && i < RATE; i++)
    tone[i] = (int16_t)lrint(8192 * sin(2 * M_PI * 440 * (double)i / RATE));
  for (int i = 0; i < n; i++, recorded++)
    {
      in[2 * i] = tone[recorded % RATE];
      in[2 * i + 1] = (int16_t)-in[2 * i];
    }
  backlog_add(in, n);
}

// What was sent, checked as it goes: a click or gap in a tone is a jump that is
// larger than the tone's own steepest step, which is 514 here
static int biggest_jump, biggest_mismatch;

static int send(void)
{
  static int16_t out[BLOCK * CHANNELS];
  static int previous;
  if (!next_block(out))
    return 0;
  for (int i = 0; i < BLOCK; i++)
    {
      if (abs(out[2 * i] - previous) > biggest_jump)
        biggest_jump = abs(out[2 * i] - previous);
      if (abs(out[2 * i] + out[2 * i + 1]) > biggest_mismatch)
        biggest_mismatch = abs(out[2 * i] + out[2 * i + 1]);
      previous = out[2 * i];
    }
  return 1;
}

// Record and send for some seconds, with OwnTone's clock this much slower (0.0001
// is 0.01%). Returns the most that was ever waiting, in seconds
static double run(double seconds, double slower)
{
  static double due; // Frames that OwnTone should have taken by now
  int most = 0;
  for (double t = 0; t < seconds; t += (double)BLOCK / RATE)
    {
      record(BLOCK);
      for (due += BLOCK * (1 - slower); due >= BLOCK && send(); due -= BLOCK)
        ;
      if (due > BLOCK)
        due = BLOCK; // It had to wait for us, and does not catch up
      if (backlog_count > most)
        most = backlog_count;
    }
  return (double)most / RATE;
}

// Play a steady tone, quiet or loud, through a device whose slider moves from one
// gain to another. The news of the move reaches us "late" buffers after the sound.
// works: whether this device lowers the sound at all. Returns the loudest that came
// out during the move, relative to the original, and in *end the level afterwards.
static double slide(float level, float from, float to, int late, int works, double *end)
{
  static float in[BUFFER_FRAMES * CHANNELS];
  static int16_t out[BUFFER_FRAMES * CHANNELS];
  double loudest = 0;
  for (int n = -100; n < 200; n++) // It moves at 0
    {
      float used = works ? (n < 0 ? from : to) : 1, heard = n < late ? from : to;
      for (int i = 0; i < BUFFER_FRAMES * CHANNELS; i++)
        in[i] = level * used * (float)sin(2 * M_PI * 440 * (i / CHANNELS) / RATE);
      *end = 0;
      if (undo_slider(in, BUFFER_FRAMES, heard, out))
        for (int i = 0; i < BUFFER_FRAMES * CHANNELS; i++)
          *end = fmax(*end, abs(out[i]) / 32768.0 / level);
      if (n >= -20)
        loudest = fmax(loudest, *end);
    }
  return loudest;
}

static void test_slider(void)
{
  // 0.004 is the slider at a quarter, 0.5 at nine tenths
  static const float gains[] = { 0.001f, 0.004f, 0.5f, 1 };
  double worst = 0, off = 0, end;
  for (int a = 0; a < 4; a++)
    for (int b = 0; b < 4; b++)
      for (int late = 0; late <= HOLD; late++)
        for (int quiet = 0; quiet < 2; quiet++)
          {
            worst = fmax(worst, slide(quiet ? 0.01f : 0.25f, gains[a], gains[b], late, 1, &end));
            off = fmax(off, fabs(end - 1));
          }
  expect(worst < 1.05, "Slider moves, news up to 140 ms late: loudest, x original", worst);
  expect(off < 0.02, "  level afterwards, off by", off);
  slide(0.25f, 0.004f, 0.5f, 30, 1, &end); // Later than we allow for
  expect(fabs(end - 1) < 0.02, "News 0.7 s late: level afterwards", end);
  worst = slide(0.25f, 0.004f, 0.004f, 0, 0, &end); // Last: it is remembered
  expect(worst < 1.05 && fabs(end - 1) < 0.02, "A device that does not lower sound: loudest", worst);
}

// Buffers of any length must come out as one unbroken tone
static void test_uneven_buffers(void)
{
  static float in[BUFFER_FRAMES * CHANNELS];
  static int16_t out[BUFFER_FRAMES * CHANNELS];
  long given = 0, got = 0;
  int previous = 0, jump = 0, held[HOLD] = { 0 }, frames;
  for (int n = 0; n < 5000; n++)
    {
      frames = n % 7 == 3 ? BUFFER_FRAMES - 200 : n % 11 == 5 ? 1 : BUFFER_FRAMES;
      for (int i = 0; i < frames; i++, given++)
        in[2 * i] = in[2 * i + 1] = 0.25f * (float)sin(2 * M_PI * 440 * (double)(given % RATE) / RATE);
      held[n % HOLD] = frames;
      int ready = undo_slider(in, frames, 1, out);
      for (int i = 0; i < ready; i++, got++)
        {
          if (got > 0 && abs(out[2 * i] - previous) > jump)
            jump = abs(out[2 * i] - previous);
          previous = out[2 * i];
        }
    }
  for (int i = 0; i < HOLD; i++)
    given -= held[i];
  expect(jump <= 520, "Buffers of uneven length: biggest jump", jump);
  expect(got == given, "  frames lost", (double)(given - got));
}

static void live(const char *state, const char *fifo)
{
  pthread_t writer;
  signal(SIGPIPE, SIG_IGN);
  fifo_path = fifo;
  state_fd = open(state, O_WRONLY | O_CREAT | O_TRUNC, 0600);
  pthread_create(&writer, NULL, run_writer, NULL);
  struct timespec start, now;
  clock_gettime(CLOCK_MONOTONIC, &start);
  for (;;)
    {
      clock_gettime(CLOCK_MONOTONIC, &now);
      double passed = (double)(now.tv_sec - start.tv_sec) + (double)(now.tv_nsec - start.tv_nsec) / 1e9;
      while ((double)recorded < passed * RATE)
        record(BLOCK);
      usleep(5000);
    }
}

int main(int argc, char **argv)
{
  if (argc == 4 && strcmp(argv[1], "--live") == 0)
    live(argv[2], argv[3]); // Never returns

  double most = run(8 * 3600, 0.0001);
  expect(most < 0.2, "8 h at the measured drift: most waiting, s", most);
  expect(backlog_lost == 0, "  frames skipped", (double)backlog_lost);
  expect(biggest_jump <= 520, "  biggest jump", biggest_jump);

  most = run(3600, 0.0008);
  expect(most < 0.3, "1 h at eight times that: most waiting, s", most);
  expect(backlog_lost == 0, "  frames skipped", (double)backlog_lost);
  expect(biggest_jump <= 520, "  biggest jump", biggest_jump);

  most = run(3600, -0.0001);
  expect(most < 0.2, "1 h with OwnTone the faster one: most waiting, s", most);

  // Stalls: shorter and much longer than the backlog can hold
  for (int seconds = 1; seconds <= 100; seconds *= 10)
    {
      long before = backlog_lost;
      for (int i = 0; i < seconds * RATE / BLOCK; i++)
        record(BLOCK);
      send();
      double left = (double)backlog_count / RATE, lost = (double)(backlog_lost - before) / RATE;
      printf("After a stall of %d s:\n", seconds);
      expect(left <= 0.11, "  waiting after one block, s", left);
      expect(fabs(lost - seconds) < 0.3, "  skipped, s", lost);
      run(60, 0.0001);
      expect(biggest_jump <= 520, "  biggest jump (no click)", biggest_jump);
    }

  most = run(60, 0.15);
  expect(most < 0.6, "A reader at 85% of real speed: most waiting, s", most);
  expect(biggest_mismatch <= 1, "Left and right were never mixed up", biggest_mismatch);
  test_uneven_buffers();
  test_slider();
  return failures != 0;
}
