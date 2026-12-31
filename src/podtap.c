/*
 * podtap - feed OwnTone's named pipe with raw audio.
 *
 *   podtap --device <UID> <fifo>   capture a Core Audio input device (macOS only)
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
 *
 * BACK-PRESSURE
 *
 *   Everything reaches the pipe through put(), which blocks. OwnTone therefore
 *   sets the pace. If it pauses, the capture stalls and Core Audio discards
 *   input. If it closes the pipe, put() waits for it to be opened again.
 *
 * FALLING BEHIND
 *
 *   BlackHole and OwnTone each keep time with their own clock. Measured on one
 *   Mac, OwnTone took about 0.01% less than BlackHole gave: 0.35 s every hour.
 *   The difference collects here, and Core Audio keeps only the last second or so.
 *   A capture that falls behind that gets silence from then on, with no error, and
 *   never catches up by itself. So late() skips the backlog while it is still small.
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
#include <signal.h>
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
// -1 means "not open". In capture mode only the audio queue's callback thread
// touches it; in tone mode only the main thread does. So there is no lock.
static int fifo_fd = -1;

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
  enum { BLOCK = 441 }; // 10 ms
  int16_t buf[BLOCK * CHANNELS];
  struct timespec next;
  uint64_t frame = 0;

  // "next" is the absolute time the following block is due. Sleeping until an
  // absolute deadline keeps the average rate exact; sleeping 10 ms each time
  // would drift slow.
  clock_gettime(CLOCK_MONOTONIC, &next);
  for (;;)
    {
      for (int i = 0; i < BLOCK; i++, frame++)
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

// --- Capture (macOS only) ---------------------------------------------------
// An AudioQueue records from the chosen device and hands filled buffers to
// on_input(). Core Audio converts the device's own format to the one asked for.
#ifdef __APPLE__
#include <AudioToolbox/AudioToolbox.h>
#include <CoreAudio/CoreAudio.h>
#include <CoreFoundation/CoreFoundation.h>
#include <mach/mach_time.h>
#include <stdatomic.h>

// About 23 ms per buffer and 0.37 s in total: room to ride out a short stall
// in the pipe without losing input
#define NUM_BUFFERS 16
#define BUFFER_FRAMES 1024

// See FALLING BEHIND. Start skipping when a buffer was recorded this many seconds
// ago, and stop when one is recent again. LATE must stay well under 1 s, which is
// about when Core Audio has thrown the sound away
#define LATE 0.5
#define RECENT 0.1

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

// How much to multiply captured sound by to undo the slider.
//
// The slider may have moved after this sound passed through the device. Undoing
// a lower setting than the one that was used would make a loud burst, so use the
// highest setting seen in longer than sound can wait in our buffers. The worst
// that can happen is half a second slightly too quiet.
static float undo_gain(void)
{
  enum { HISTORY = NUM_BUFFERS + 4 }; // One entry per buffer
  static float seen[HISTORY];
  static unsigned next;
  float highest = 0;

  seen[next++ % HISTORY] = atomic_load(&device_gain);
  for (int i = 0; i < HISTORY; i++)
    highest = fmaxf(highest, seen[i]);
  return highest > 0 ? 1 / highest : 1;
}

// True if this buffer should be thrown away to catch up. ts: when it was recorded.
// Skipped buffers do not go through the slow pipe, so catching up takes a moment
// and costs about half a second of sound.
static int late(const AudioTimeStamp *ts)
{
  static int skipping;
  static mach_timebase_info_data_t base;
  uint64_t now = mach_absolute_time();

  if (!(ts->mFlags & kAudioTimeStampHostTimeValid) || ts->mHostTime > now)
    return 0;
  if (base.denom == 0)
    mach_timebase_info(&base);
  double age = (double)(now - ts->mHostTime) * base.numer / base.denom / 1e9;
  skipping = age > (skipping ? RECENT : LATE);
  return skipping;
}

// Called by Core Audio on its own thread each time a buffer is full. It sends
// the audio on and gives the buffer back to the queue. The signature is fixed
// by AudioQueueNewInput, hence the unused parameters.
static void on_input(void *user, AudioQueueRef queue, AudioQueueBufferRef buf,
                     const AudioTimeStamp *ts, UInt32 npackets,
                     const AudioStreamPacketDescription *desc)
{
  // Silence detector. macOS can deny microphone access by delivering zeros
  // with no error, which looks exactly like a working capture
  static UInt64 frames;
  static int warned, heard; // heard: any non-zero sample seen so far
  static int no_undo;
  static int16_t out[BUFFER_FRAMES * CHANNELS];
  const float *s = buf->mAudioData;
  UInt32 count = buf->mAudioDataByteSize / sizeof(float);
  float undo = undo_gain(), peak = 0;

  (void)user; (void)npackets; (void)desc;

  for (UInt32 i = 0; i < count && !heard; i++)
    heard = s[i] != 0;
  frames += count / CHANNELS;
  if (!heard && !warned && frames > 10 * RATE)
    {
      fprintf(stderr, "podtap: only silence for 10 s. Either nothing is playing, or macOS is "
                      "withholding audio: check Privacy & Security > Microphone.\n");
      warned = 1;
    }

  for (UInt32 i = 0; i < count; i++)
    peak = fmaxf(peak, fabsf(s[i]));
  // Full scale is 1. Far beyond it means the device did not lower the sound, so
  // there was nothing to undo: another BlackHole version, perhaps. Never blast
  if (!no_undo && peak * undo > 2)
    {
      fprintf(stderr, "podtap: the volume slider does not change the captured sound; leaving it as it is.\n");
      no_undo = 1;
    }
  if (no_undo)
    undo = 1;
  for (UInt32 i = 0; i < count; i++)
    out[i] = (int16_t)lrintf(fminf(fmaxf(s[i] * undo * 32768, -32768), 32767));

  if (!late(ts))
    put(out, count * sizeof(int16_t));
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
  // All the work happens in on_input(); just stay alive until killed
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
  if (argc == 4 && strcmp(argv[1], "--device") == 0)
    {
      fifo_path = argv[3];
      run_device(argv[2]);
    }
  fprintf(stderr, "usage: podtap --device <UID> <fifo> | podtap --tone <fifo> | "
                  "podtap --volume <UID> [0..1]\n");
  return 2;
}
