/*
 * podtap - feed OwnTone's named pipe with raw audio.
 *
 *   podtap --device <UID> [<state>] <fifo>
 *                                  capture a Core Audio input device (macOS only)
 *   podtap --tone <fifo>           play a quiet repeating chime, in real time
 *   podtap --volume <UID>          print the device's volume slider (macOS only)
 *   podtap --volume <UID> <0..1>   set the slider, and unmute
 *
 * WHERE IT FITS
 *
 *   any Mac app -> BlackHole 2ch -> [podtap] -> named pipe -> OwnTone -> HomePods
 *
 *   ./pods (Python) starts and stops this program. It is never run by a service
 *   manager. It runs until it is killed (SIGTERM from ./pods).
 *
 * CONTRACT WITH THE OTHER PARTS (change both sides together)
 *
 *   - Format on the pipe: raw PCM, no header, 44100 Hz, signed 16-bit native
 *     (little-endian on Macs), 2 channels interleaved L R. The same numbers are
 *     in the CONFIG template in ./pods (pipe_sample_rate, pipe_bits_per_sample).
 *   - ./pods finds the running process by looking for "bin/podtap" in its
 *     command line, so keep the binary's name and location.
 *   - While capturing, stdout gets one line now and one each time the slider or
 *     mute changes: "<slider 0..1> <muted 0 or 1>". --volume prints the same.
 *     cmd__follow in ./pods reads these and sets the speakers.
 *   - Messages go to stderr. ./pods saves them in engine/podtap.log, shows them
 *     if podtap dies within 1 s of starting, and includes them in ./pods log.
 *     An empty log means nothing went wrong.
 *   - <state> is a file, rewritten once a second as sound goes into the pipe:
 *     "<now> <last time it was not silent, or 0> <start>", in Unix seconds.
 *     capture_sound() in ./pods reads it. If <now> is old, nothing is flowing.
 *   - Outside this repo, a program searches macOS's log for this process's name
 *     and "frames of silence". See "Who relies on podpipe" in CONTRIBUTING.md.
 *
 * KEEPING UP (read this before changing anything about timing)
 *
 *   OwnTone sets the pace: writing to the pipe waits until it has taken what is
 *   already there. Core Audio must never be made to wait. It keeps only about the
 *   last second of sound. A capture that falls further behind gets silence from
 *   then on, with no error, and does not recover by itself. On 2026-12-30 that
 *   made every speaker silent after 7.5 hours.
 *
 *   So two threads, with a backlog between them:
 *
 *     Core Audio's thread: on_input() -> backlog_add()          never waits
 *     our writer thread:   next_block() -> put() -> the pipe    waits for OwnTone
 *
 *   The backlog would grow, because BlackHole and OwnTone each keep time with
 *   their own clock. Measured on one Mac: OwnTone took 0.01% less than BlackHole
 *   gave, 0.35 s an hour. next_block() keeps it short in two ways:
 *
 *     slow drift     fit 1025 frames into 1024, now and then. Nobody can hear it
 *     sudden stall   more than 0.5 s waiting: skip to the present, and log it
 *
 *   If OwnTone closes the pipe, put() waits for it to be opened again, and what
 *   is recorded meanwhile is thrown away.
 *
 * THE VOLUME SLIDER
 *
 *   While BlackHole is the Mac's output, the volume keys and slider are its. It
 *   applies them to the sound it hands us (64 dB from top to bottom), which would
 *   reach the speakers one buffer, about 2 s, late and on top of the speakers'
 *   own volume. So we undo it here and let ./pods set the speakers instead. The
 *   sound is 32-bit float until after that, so quiet settings lose nothing.
 *   At the very bottom, or muted, BlackHole hands over silence: nothing to undo.
 *
 * BUILD
 *
 *   install.sh compiles this file. On other systems only --tone works:
 *     cc -O2 -Wall -o podtap src/podtap.c -lm
 */
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define RATE 44100   // Frames per second. Must match pipe_sample_rate in ./pods
#define CHANNELS 2   // Stereo, interleaved
// A "frame" is one sample for each channel: the smallest unit that can be cut
// from the stream without swapping left and right or splitting a sample
#define FRAME_BYTES (CHANNELS * (int)sizeof(int16_t))

// Set once in main(), before any thread exists
static const char *fifo_path;
// -1 means "not open". In capture mode only the writer thread touches it; in tone
// mode only the main thread does. So there is no lock.
static int fifo_fd = -1;
// The state file, or -1. Opened in main, then used by the writer thread only
static int state_fd = -1;

// Exit with a message built from errno. For failed system calls only
static void die(const char *what)
{
  fprintf(stderr, "podtap: %s: %s\n", what, strerror(errno));
  exit(1);
}

// Open the pipe for writing. Blocks until OwnTone opens the other end.
// Refuses anything that is not a named pipe, so a wrong path cannot fill a
// regular file with audio. ./pods creates the pipe; podtap never does.
static void open_fifo(void)
{
  struct stat st;

  if (stat(fifo_path, &st) < 0)
    die(fifo_path);
  if (!S_ISFIFO(st.st_mode))
    {
      fprintf(stderr, "podtap: %s is not a named pipe\n", fifo_path);
      exit(1);
    }
  do
    fifo_fd = open(fifo_path, O_WRONLY); // Blocks until OwnTone is reading
  while (fifo_fd < 0 && errno == EINTR);
  if (fifo_fd < 0)
    die(fifo_path);
}

// Write one block to the pipe, completely, opening it first if needed.
// Returns early, dropping the rest of the block, only if the reader closed.
// Callers must pass whole frames.
static void put(const void *data, size_t len)
{
  const char *p = data;

  while (len > 0)
    {
      if (fifo_fd < 0)
        open_fifo();

      ssize_t n = write(fifo_fd, p, len);
      if (n > 0)
        {
          p += n;
          len -= (size_t)n;
        }
      else if (n < 0 && errno == EPIPE)
        {
          // The reader has gone (SIGPIPE is ignored in main, so we get EPIPE).
          // A new reader must start on a frame boundary, so drop the rest of
          // this block. Closing also discards what the old reader left unread,
          // so a new one is safe from here on. One that opens the pipe before
          // we get here inherits the leftovers, and must have been reading
          // whole frames, as OwnTone does.
          close(fifo_fd);
          fifo_fd = -1;
          return;
        }
      else if (n < 0 && errno != EINTR) // EINTR: just retry the write
        die("write");
    }
}

// Test signal for "./pods tone": two decaying notes (E5, then A5) every 2 s.
// It needs no Mac audio, so it tests pipe -> OwnTone -> speakers on its own.
// Never returns.
static void run_tone(void)
{
  enum { STEP = 441 }; // 10 ms
  int16_t buf[STEP * CHANNELS];
  struct timespec next;
  uint64_t frame = 0;

  // "next" is the absolute time the following block is due. Sleeping until an
  // absolute deadline keeps the average rate exact; sleeping 10 ms each time
  // would drift slow.
  clock_gettime(CLOCK_MONOTONIC, &next);
  for (;;)
    {
      for (int i = 0; i < STEP; i++, frame++)
        {
          double t = (double)(frame % (2 * RATE)) / RATE; // Repeats every 2 s
          double s = 0;
          // Each note: sine of the pitch in Hz times an exponential fade
          if (t < 0.6)
            s += sin(2 * M_PI * 659.26 * t) * exp(-6 * t);
          if (t >= 0.25 && t < 0.95)
            s += sin(2 * M_PI * 880.0 * (t - 0.25)) * exp(-6 * (t - 0.25));
          // Same value left and right. 0.35 keeps it quiet and, with the two
          // notes overlapping, well short of clipping
          buf[2 * i] = buf[2 * i + 1] = (int16_t)(s * 0.35 * 32767);
        }
      put(buf, sizeof(buf));

      // Advance the deadline by one block, carrying nanoseconds into seconds
      next.tv_nsec += 10 * 1000 * 1000;
      if (next.tv_nsec >= 1000000000L)
        {
          next.tv_nsec -= 1000000000L;
          next.tv_sec++;
        }
      struct timespec now;
      clock_gettime(CLOCK_MONOTONIC, &now);
      long long ns = (next.tv_sec - now.tv_sec) * 1000000000LL + (next.tv_nsec - now.tv_nsec);
      if (ns > 0)
        {
          struct timespec wait = { ns / 1000000000LL, ns % 1000000000LL };
          nanosleep(&wait, NULL);
        }
      else if (ns < -500000000LL)
        next = now; // Blocked for a while: do not burst to catch up
    }
}

// --- Backlog ----------------------------------------------------------------
// Sound that has been recorded and not yet sent. See KEEPING UP at the top.
// Nothing here needs a Mac: tests/test_backlog.c runs hours of it in seconds.
//
// All sizes are in frames.
#if defined(__APPLE__) || defined(TEST_BACKLOG)

#define BLOCK 1024                  // Sent at a time: 23 ms
#define BACKLOG_SIZE (2 * RATE)     // When full, the oldest sound is lost
#define SLACK (RATE * 15 / 100)     // More than this waiting is too much...
#define PATIENCE (2 * RATE / BLOCK) // ...if it lasts this many blocks (2 s)
#define LATE (RATE / 2)             // More than this waiting: skip...
#define RECENT (RATE / 10)          // ...until this much is left

// One line for the log, with the time. For things that happen while running
static void say(const char *format, ...)
{
  char when[32], text[256];
  time_t now = time(NULL);
  struct tm local;
  va_list args;

  strftime(when, sizeof(when), "%Y-%m-%d %H:%M:%S", localtime_r(&now, &local));
  va_start(args, format);
  vsnprintf(text, sizeof(text), format, args);
  va_end(args);
  fprintf(stderr, "%s podtap: %s\n", when, text);
}

struct stage { const char *name; int before; long n, clicks; };
static void watch(struct stage *s, const int16_t *b, int frames)
{
  for (int i = 0; i < frames; i++, s->n++)
    {
      int v = b[2 * i];
      if (s->n && abs(v - s->before) > 540 && ++s->clicks <= 40)
        fprintf(stderr, "STAGE %s click at frame %ld (%.3f s), i=%d, %d -> %d, waiting %d\n", s->name, s->n,
                (double)s->n / RATE, i, s->before, v, -1);
      s->before = v;
    }
}
static pthread_mutex_t backlog_lock = PTHREAD_MUTEX_INITIALIZER; // For all below
static pthread_cond_t backlog_grew = PTHREAD_COND_INITIALIZER;
static int16_t backlog[BACKLOG_SIZE * CHANNELS]; // A ring
static int backlog_start;  // Index of the oldest frame
static int backlog_count;  // Frames waiting
static long backlog_lost;  // Frames thrown away and not logged yet

// Forget the oldest frames. Call with the lock held, and not for more than wait
static void backlog_drop(int frames)
{
  backlog_start = (backlog_start + frames) % BACKLOG_SIZE;
  backlog_count -= frames;
}

// Take the oldest frames out. Call with the lock held, and not for more than wait
static void backlog_take(int16_t *out, int frames)
{
  int first = BACKLOG_SIZE - backlog_start; // Before the ring wraps around

  if (first > frames)
    first = frames;
  memcpy(out, backlog + backlog_start * CHANNELS, (size_t)first * FRAME_BYTES);
  memcpy(out + first * CHANNELS, backlog, (size_t)(frames - first) * FRAME_BYTES);
  backlog_drop(frames);
}

// Add newly recorded sound, at most BACKLOG_SIZE frames. Never waits for more
// than a copy, so it is safe on Core Audio's thread
static void backlog_add(const int16_t *in, int frames)
{
  pthread_mutex_lock(&backlog_lock);
  int excess = backlog_count + frames - BACKLOG_SIZE;
  if (excess > 0)
    {
      backlog_drop(excess);
      backlog_lost += excess;
    }
  int end = (backlog_start + backlog_count) % BACKLOG_SIZE;
  int first = BACKLOG_SIZE - end;
  if (first > frames)
    first = frames;
  memcpy(backlog + end * CHANNELS, in, (size_t)first * FRAME_BYTES);
  memcpy(backlog, in + first * CHANNELS, (size_t)(frames - first) * FRAME_BYTES);
  backlog_count += frames;
  pthread_cond_signal(&backlog_grew);
  pthread_mutex_unlock(&backlog_lock);
}

// Get the next BLOCK frames to send, and keep the backlog short. Returns 0 if not
// enough has been recorded yet. Call with the lock held.
static int next_block(int16_t *out)
{
  static int16_t in[(BLOCK + 1) * CHANNELS];
  static int16_t last[CHANNELS]; // The last frame sent
  static int slack; // Blocks in a row that found too much waiting
  int waiting = backlog_count;

  if (waiting < BLOCK + 1)
    return 0;
  slack = waiting > SLACK ? slack + 1 : 0;

  if (waiting > LATE)
    {
      say("SKIP with %d waiting", waiting);
      int skip = waiting - RECENT;
      backlog_drop(skip);
      backlog_lost += skip;
      backlog_take(in, BLOCK);
      // Fade in from the last frame sent, or the jump would be a click. The sound
      // that followed it may be gone already, so it cannot be used for this
      for (int i = 0; i < BLOCK * CHANNELS; i++)
        {
          int part = i / CHANNELS; // 0 at the start of the block, BLOCK at the end
          out[i] = (int16_t)((last[i % CHANNELS] * (BLOCK - part) + in[i] * part) / BLOCK);
        }
      slack = 0;
    }
  else if (slack > PATIENCE)
    {
      // Read 1025 frames slightly too fast: start on the first and end one frame
      // further on than usual, sliding evenly between neighbours. It uses up to
      // 43 frames a second, ten times the drift measured
      backlog_take(in, BLOCK + 1);
      for (int i = 0; i < BLOCK * CHANNELS; i++)
        {
          int part = i / CHANNELS;
          out[i] = (int16_t)((in[i] * (BLOCK - part) + in[i + CHANNELS] * part) / BLOCK);
        }
    }
  else
    backlog_take(out, BLOCK);
  memcpy(last, out + (BLOCK - 1) * CHANNELS, sizeof(last));
  return 1;
}

// Say how much was skipped, at most once a minute, in case it goes on and on
static void log_skips(void)
{
  static time_t last;
  time_t now = time(NULL);

  pthread_mutex_lock(&backlog_lock);
  long lost = backlog_lost;
  if (lost && now - last >= 60)
    backlog_lost = 0;
  else
    lost = 0;
  pthread_mutex_unlock(&backlog_lock);
  if (lost)
    {
      last = now;
      say("OwnTone stopped taking sound for a while; skipped %.1f s to catch up.", (double)lost / RATE);
    }
}

// Once a second, note whether what goes to the speakers is sound or silence. It is
// called after the pipe has taken the block, so it stops when the flow stops
static void note_state(const int16_t *block)
{
  static time_t start, written, sound;
  time_t now = time(NULL);
  char text[64];

  if (start == 0)
    start = now;
  // 16 of 32768 is 66 dB below full level: dither and rounding, not sound
  for (int i = 0; i < BLOCK * CHANNELS && sound != now; i++)
    if (abs(block[i]) > 16)
      sound = now;
  if (state_fd < 0 || now == written)
    return;
  written = now;
  // Always the same length, so a reader never finds the end of an older line
  int n = snprintf(text, sizeof(text), "%012lld %012lld %012lld\n", (long long)now, (long long)sound, (long long)start);
  if (pwrite(state_fd, text, (size_t)n, 0) < 0)
    state_fd = -1; // Not worth stopping the sound for
}

// The writer thread. Never returns
static void *run_writer(void *unused)
{
  static int16_t out[BLOCK * CHANNELS];

  (void)unused;
  for (;;)
    {
      pthread_mutex_lock(&backlog_lock);
      while (!next_block(out))
        pthread_cond_wait(&backlog_grew, &backlog_lock);
      pthread_mutex_unlock(&backlog_lock);
      static struct stage c = { "3-before-pipe", 0, 0, 0 };
      watch(&c, out, BLOCK);
      put(out, sizeof(out));
      note_state(out);
      log_skips();
    }
  return NULL;
}

// --- Undoing the volume slider -----------------------------------------------
// See THE VOLUME SLIDER at the top. Also tested by tests/test_backlog.c.

// About 23 ms per buffer and 0.37 s in total. on_input() returns at once, so this
// is only for moments when the Mac is too busy to run it
#define NUM_BUFFERS 16
#define BUFFER_FRAMES 1024
#define HOLD 6 // Buffers held back, 140 ms. See undo_slider()

// Take a newly recorded buffer, and give back in out the one recorded HOLD buffers
// ago, at its original level. Returns 0 while there is none yet.
// gain: what the device multiplies sound by at present, as far as we have heard.
//
// We cannot tell exactly which buffer the slider moved in. The news may come after
// the sound it applies to, and sound may have waited before it got here. Undoing a
// lower setting than was used would make a loud burst: up to 1500 times too loud.
// So use the highest setting from well before this buffer to HOLD after it. The
// worst that can happen is half a second slightly too quiet.
static int undo_slider(const float *in, float gain, int16_t *out)
{
  enum { HISTORY = HOLD + NUM_BUFFERS + 4, SAMPLES = BUFFER_FRAMES * CHANNELS };
  static float held[HOLD][SAMPLES], seen[HISTORY];
  static unsigned count;
  static int doubtful, no_undo;
  float *slot = held[count % HOLD];
  float highest = 0, lowest = 1, peak = 0;
  int ready = count >= HOLD;

  seen[count++ % HISTORY] = gain;
  for (int i = 0; i < HISTORY; i++)
    {
      highest = fmaxf(highest, seen[i]);
      lowest = fminf(lowest, seen[i]);
    }
  for (int i = 0; ready && i < SAMPLES; i++)
    peak = fmaxf(peak, fabsf(slot[i]));

  // At 0 the device gives silence, so there is nothing to undo
  float undo = highest > 0 && !no_undo ? 1 / highest : 1;
  if (peak * undo > 2)
    {
      // Full scale is 1, so the device did not lower this sound as we believed.
      // Never blast. If it goes on for a second with the slider at rest, it does
      // not lower sound at all: another BlackHole version, perhaps
      undo = 1;
      doubtful = highest == lowest ? doubtful + 1 : 0;
      if (doubtful > RATE / BUFFER_FRAMES)
        {
          say("the volume slider does not change the captured sound; leaving it as it is.");
          no_undo = 1;
        }
    }
  else if (highest != lowest)
    doubtful = 0;

  for (int i = 0; ready && i < SAMPLES; i++)
    out[i] = (int16_t)lrintf(fminf(fmaxf(slot[i] * undo * 32768, -32768), 32767));
  memcpy(slot, in, sizeof(held[0]));
  return ready;
}

#endif

// --- Capture (macOS only) ---------------------------------------------------
// An AudioQueue records from the chosen device and hands filled buffers to
// on_input(). Core Audio converts the device's own format to the one asked for.
#ifdef __APPLE__
#include <AudioToolbox/AudioToolbox.h>
#include <CoreAudio/CoreAudio.h>
#include <CoreFoundation/CoreFoundation.h>
#include <stdatomic.h>

// Exit on any Core Audio error. "what" names the step for the log
static void check(OSStatus err, const char *what)
{
  if (err == noErr)
    return;
  fprintf(stderr, "podtap: %s failed (OSStatus %d)\n", what, (int)err);
  exit(1);
}

// --- The device's volume slider

static AudioObjectID find_device(const char *uid)
{
  AudioObjectPropertyAddress address = { kAudioHardwarePropertyTranslateUIDToDevice,
    kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain };
  CFStringRef cfuid = CFStringCreateWithCString(NULL, uid, kCFStringEncodingUTF8);
  AudioObjectID device = kAudioObjectUnknown;
  UInt32 size = sizeof(device);

  if (cfuid == NULL)
    return kAudioObjectUnknown;
  AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, sizeof(cfuid), &cfuid, &size, &device);
  CFRelease(cfuid);
  return device;
}

static AudioObjectPropertyAddress output_property(AudioObjectPropertySelector selector)
{
  AudioObjectPropertyAddress address = { selector, kAudioObjectPropertyScopeOutput,
    kAudioObjectPropertyElementMain };
  return address;
}

// Read one 4-byte value. Returns 0 if the device does not have it
static int read_property(AudioObjectID device, AudioObjectPropertySelector selector, void *value)
{
  AudioObjectPropertyAddress address = output_property(selector);
  UInt32 size = 4;
  return AudioObjectHasProperty(device, &address) &&
         AudioObjectGetPropertyData(device, &address, 0, NULL, &size, value) == noErr;
}

// What the device multiplies the sound by, 0..1. Written by the listener,
// read by the capture callback
static _Atomic float device_gain = 1;

// Print the slider's position and note its effect. Returns 0 if it has none
static int read_volume(AudioObjectID device)
{
  Float32 slider, decibels;
  UInt32 muted = 0;

  if (!read_property(device, kAudioDevicePropertyVolumeScalar, &slider) ||
      !read_property(device, kAudioDevicePropertyVolumeDecibels, &decibels))
    return 0;
  read_property(device, kAudioDevicePropertyMute, &muted);
  atomic_store(&device_gain, slider > 0 ? powf(10, decibels / 20) : 0);
  printf("%.4f %d\n", slider, muted != 0);
  fflush(stdout);
  return 1;
}

// Called by Core Audio on a thread of its own when the slider or mute changes
static OSStatus on_volume(AudioObjectID device, UInt32 n, const AudioObjectPropertyAddress *changed, void *user)
{
  (void)n; (void)changed; (void)user;
  read_volume(device);
  return noErr;
}

static int volume_command(const char *uid, const char *value)
{
  AudioObjectID device = find_device(uid);

  if (device != kAudioObjectUnknown && value != NULL)
    {
      Float32 slider = strtof(value, NULL);
      UInt32 muted = 0;
      AudioObjectPropertyAddress volume = output_property(kAudioDevicePropertyVolumeScalar);
      AudioObjectPropertyAddress mute = output_property(kAudioDevicePropertyMute);
      AudioObjectSetPropertyData(device, &volume, 0, NULL, sizeof(slider), &slider);
      AudioObjectSetPropertyData(device, &mute, 0, NULL, sizeof(muted), &muted);
    }
  if (device != kAudioObjectUnknown && read_volume(device))
    return 0;
  fprintf(stderr, "podtap: %s has no volume control\n", uid);
  return 1;
}

// Called by Core Audio on its own thread each time a buffer is full. It adds the
// sound to the backlog and gives the buffer back to the queue. It must not wait
// for anything: see KEEPING UP. The signature is fixed
// by AudioQueueNewInput, hence the unused parameters.
static void on_input(void *user, AudioQueueRef queue, AudioQueueBufferRef buf,
                     const AudioTimeStamp *ts, UInt32 npackets,
                     const AudioStreamPacketDescription *desc)
{
  // Silence detector. macOS can deny microphone access by delivering zeros
  // with no error, which looks exactly like a working capture
  static UInt64 frames;
  static int warned, heard; // heard: any non-zero sample seen so far
  static int16_t out[BUFFER_FRAMES * CHANNELS];
  const float *s = buf->mAudioData;
  UInt32 count = buf->mAudioDataByteSize / sizeof(float);

  (void)user; (void)npackets; (void)desc;
  static double expected;
  if (expected && ts->mSampleTime != expected)
    say("GAP: Core Audio's time jumped by %.0f frames", ts->mSampleTime - expected);
  expected = ts->mSampleTime + count / CHANNELS;
  // Clicks in what Core Audio hands us, before anything here touches it
  static float before; static long raw, at;
  for (UInt32 i = 0; i < count; i += CHANNELS, at++)
    {
      if (at && fabsf(s[i] - before) > 540.0f / 32768)
        raw++;
      before = s[i];
    }
  static long told; static int n;
  if (++n % 215 == 0 && raw != told)
    { say("RAW: %ld clicks so far, by %.0f s", raw, (double)at / RATE); told = raw; }

  for (UInt32 i = 0; i < count && !heard; i++)
    heard = s[i] != 0;
  frames += count / CHANNELS;
  if (!heard && !warned && frames > 10 * RATE)
    {
      say("only silence for 10 s. Either nothing is playing, or macOS is "
          "withholding audio: check Privacy & Security > Microphone.");
      warned = 1;
    }

  // Core Audio always fills the buffers; a short one could only be the last
  if (count == BUFFER_FRAMES * CHANNELS && undo_slider(s, atomic_load(&device_gain), out))
    {
      static struct stage b = { "2-after-undo", 0, 0, 0 };
      watch(&b, out, BUFFER_FRAMES);
      backlog_add(out, BUFFER_FRAMES);
    }
  static int16_t rawi[BUFFER_FRAMES * CHANNELS];
  for (UInt32 i = 0; i < count; i++)
    rawi[i] = (int16_t)(s[i] * 32767);
  static struct stage a = { "1-raw", 0, 0, 0 };
  watch(&a, rawi, (int)count / CHANNELS);
  AudioQueueEnqueueBuffer(queue, buf, 0, NULL);
}

// Record from the device with this Core Audio UID (stable across reboots,
// unlike its number). Only this device is opened. Never returns.
static void run_device(const char *uid)
{
  // The rate and channels of the pipe, but in float: see THE VOLUME SLIDER
  enum { FLOAT_FRAME = CHANNELS * sizeof(float) };
  AudioStreamBasicDescription fmt = {
    .mSampleRate = RATE,
    .mFormatID = kAudioFormatLinearPCM,
    .mFormatFlags = kAudioFormatFlagsNativeFloatPacked,
    .mBytesPerPacket = FLOAT_FRAME,
    .mFramesPerPacket = 1,
    .mBytesPerFrame = FLOAT_FRAME,
    .mChannelsPerFrame = CHANNELS,
    .mBitsPerChannel = 32,
  };
  AudioQueueRef queue;
  CFStringRef cfuid = CFStringCreateWithCString(NULL, uid, kCFStringEncodingUTF8);

  if (cfuid == NULL)
    {
      fprintf(stderr, "podtap: bad device UID\n");
      exit(1);
    }

  // Before the capture starts, so that its first buffer is already right
  AudioObjectID device = find_device(uid);
  if (device != kAudioObjectUnknown && read_volume(device))
    {
      AudioObjectPropertyAddress volume = output_property(kAudioDevicePropertyVolumeScalar);
      AudioObjectPropertyAddress mute = output_property(kAudioDevicePropertyMute);
      check(AudioObjectAddPropertyListener(device, &volume, on_volume, NULL), "watching the volume");
      if (AudioObjectHasProperty(device, &mute))
        check(AudioObjectAddPropertyListener(device, &mute, on_volume, NULL), "watching mute");
    }

  pthread_t writer;
  if ((errno = pthread_create(&writer, NULL, run_writer, NULL)) != 0)
    die("starting the writer thread");

  // NULL run loop: callbacks arrive on the queue's own thread
  check(AudioQueueNewInput(&fmt, on_input, NULL, NULL, NULL, 0, &queue), "AudioQueueNewInput");
  check(AudioQueueSetProperty(queue, kAudioQueueProperty_CurrentDevice, &cfuid, sizeof(cfuid)),
        "selecting the capture device");
  for (int i = 0; i < NUM_BUFFERS; i++)
    {
      AudioQueueBufferRef buf;
      check(AudioQueueAllocateBuffer(queue, BUFFER_FRAMES * FLOAT_FRAME, &buf), "AudioQueueAllocateBuffer");
      check(AudioQueueEnqueueBuffer(queue, buf, 0, NULL), "AudioQueueEnqueueBuffer");
    }
  check(AudioQueueStart(queue, NULL), "AudioQueueStart");
  // All the work happens in the two threads; just stay alive until killed
  for (;;)
    pause();
}
#else
// Stub so the file still compiles elsewhere, for testing --tone
static void run_device(const char *uid)
{
  fprintf(stderr, "podtap: capturing '%s' needs macOS\n", uid);
  exit(1);
}

static int volume_command(const char *uid, const char *value)
{
  (void)value;
  fprintf(stderr, "podtap: the volume of '%s' needs macOS\n", uid);
  return 1;
}
#endif

int main(int argc, char **argv)
{
  // Without this, OwnTone closing the pipe would kill us. See put()
  signal(SIGPIPE, SIG_IGN);

  if ((argc == 3 || argc == 4) && strcmp(argv[1], "--volume") == 0)
    return volume_command(argv[2], argc == 4 ? argv[3] : NULL);

  // Both run_ functions loop forever, so falling through means bad arguments

  if (argc == 3 && strcmp(argv[1], "--tone") == 0)
    {
      fifo_path = argv[2];
      run_tone();
    }
  if ((argc == 4 || argc == 5) && strcmp(argv[1], "--device") == 0)
    {
      fifo_path = argv[argc - 1];
      if (argc == 5 && (state_fd = open(argv[3], O_WRONLY | O_CREAT | O_TRUNC, 0600)) < 0)
        die(argv[3]);
      run_device(argv[2]);
    }
  fprintf(stderr, "usage: podtap --device <UID> [<state>] <fifo> | podtap --tone <fifo> | "
                  "podtap --volume <UID> [0..1]\n");
  return 2;
}
