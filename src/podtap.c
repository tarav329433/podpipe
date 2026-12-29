/*
 * podtap - feed OwnTone's named pipe with raw audio.
 *
 *   podtap --device <UID> <fifo>   capture a Core Audio input device (macOS only)
 *   podtap --tone <fifo>           play a quiet repeating chime, in real time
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
#include <CoreFoundation/CoreFoundation.h>

// About 23 ms per buffer and 0.37 s in total: room to ride out a short stall
// in the pipe without losing input
#define NUM_BUFFERS 16
#define BUFFER_FRAMES 1024

// Exit on any Core Audio error. "what" names the step for the log
static void check(OSStatus err, const char *what)
{
  if (err == noErr)
    return;
  fprintf(stderr, "podtap: %s failed (OSStatus %d)\n", what, (int)err);
  exit(1);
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
  const int16_t *s = buf->mAudioData;
  UInt32 count = buf->mAudioDataByteSize / sizeof(int16_t);

  (void)user; (void)ts; (void)npackets; (void)desc;

  for (UInt32 i = 0; i < count && !heard; i++)
    heard = s[i] != 0;
  frames += count / CHANNELS;
  if (!heard && !warned && frames > 10 * RATE)
    {
      fprintf(stderr, "podtap: only silence for 10 s. Either nothing is playing, or macOS is "
                      "withholding audio: check Privacy & Security > Microphone.\n");
      warned = 1;
    }

  put(buf->mAudioData, buf->mAudioDataByteSize);
  AudioQueueEnqueueBuffer(queue, buf, 0, NULL);
}

// Record from the device with this Core Audio UID (stable across reboots,
// unlike its number). Only this device is opened. Never returns.
static void run_device(const char *uid)
{
  // Must describe the same format as RATE, CHANNELS and int16_t above
  AudioStreamBasicDescription fmt = {
    .mSampleRate = RATE,
    .mFormatID = kAudioFormatLinearPCM,
    .mFormatFlags = kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
    .mBytesPerPacket = FRAME_BYTES,
    .mFramesPerPacket = 1,
    .mBytesPerFrame = FRAME_BYTES,
    .mChannelsPerFrame = CHANNELS,
    .mBitsPerChannel = 16,
  };
  AudioQueueRef queue;
  CFStringRef cfuid = CFStringCreateWithCString(NULL, uid, kCFStringEncodingUTF8);

  if (cfuid == NULL)
    {
      fprintf(stderr, "podtap: bad device UID\n");
      exit(1);
    }

  // NULL run loop: callbacks arrive on the queue's own thread
  check(AudioQueueNewInput(&fmt, on_input, NULL, NULL, NULL, 0, &queue), "AudioQueueNewInput");
  check(AudioQueueSetProperty(queue, kAudioQueueProperty_CurrentDevice, &cfuid, sizeof(cfuid)),
        "selecting the capture device");
  for (int i = 0; i < NUM_BUFFERS; i++)
    {
      AudioQueueBufferRef buf;
      check(AudioQueueAllocateBuffer(queue, BUFFER_FRAMES * FRAME_BYTES, &buf), "AudioQueueAllocateBuffer");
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
#endif

int main(int argc, char **argv)
{
  // Without this, OwnTone closing the pipe would kill us. See put()
  signal(SIGPIPE, SIG_IGN);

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
  fprintf(stderr, "usage: podtap --device <UID> <fifo> | podtap --tone <fifo>\n");
  return 2;
}
