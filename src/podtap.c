/*
 * podtap - feed OwnTone's named pipe with 44.1 kHz / 16-bit / stereo PCM.
 *
 *   podtap --device <UID> <fifo>   capture a Core Audio input device (macOS)
 *   podtap --tone <fifo>           play a quiet repeating chime, in real time
 *
 * Everything reaches the pipe through put(), which blocks. If OwnTone pauses,
 * the capture stalls and Core Audio discards input. If OwnTone closes the pipe,
 * put() waits for it to be opened again.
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

#define RATE 44100
#define CHANNELS 2
#define FRAME_BYTES (CHANNELS * (int)sizeof(int16_t))

static const char *fifo_path;
static int fifo_fd = -1;

static void die(const char *what)
{
  fprintf(stderr, "podtap: %s: %s\n", what, strerror(errno));
  exit(1);
}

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
          // The reader has gone. A new reader must start on a frame boundary,
          // so drop the rest of this block.
          close(fifo_fd);
          fifo_fd = -1;
          return;
        }
      else if (n < 0 && errno != EINTR)
        die("write");
    }
}

static void run_tone(void)
{
  enum { BLOCK = 441 }; // 10 ms
  int16_t buf[BLOCK * CHANNELS];
  struct timespec next;
  uint64_t frame = 0;

  clock_gettime(CLOCK_MONOTONIC, &next);
  for (;;)
    {
      for (int i = 0; i < BLOCK; i++, frame++)
        {
          double t = (double)(frame % (2 * RATE)) / RATE; // Repeats every 2 s
          double s = 0;
          if (t < 0.6)
            s += sin(2 * M_PI * 659.26 * t) * exp(-6 * t);
          if (t >= 0.25 && t < 0.95)
            s += sin(2 * M_PI * 880.0 * (t - 0.25)) * exp(-6 * (t - 0.25));
          buf[2 * i] = buf[2 * i + 1] = (int16_t)(s * 0.35 * 32767);
        }
      put(buf, sizeof(buf));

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

#ifdef __APPLE__
#include <AudioToolbox/AudioToolbox.h>
#include <CoreFoundation/CoreFoundation.h>

#define NUM_BUFFERS 16
#define BUFFER_FRAMES 1024

static void check(OSStatus err, const char *what)
{
  if (err == noErr)
    return;
  fprintf(stderr, "podtap: %s failed (OSStatus %d)\n", what, (int)err);
  exit(1);
}

static void on_input(void *user, AudioQueueRef queue, AudioQueueBufferRef buf,
                     const AudioTimeStamp *ts, UInt32 npackets,
                     const AudioStreamPacketDescription *desc)
{
  static UInt64 frames;
  static int warned, heard;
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

static void run_device(const char *uid)
{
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
  for (;;)
    pause();
}
#else
static void run_device(const char *uid)
{
  fprintf(stderr, "podtap: capturing '%s' needs macOS\n", uid);
  exit(1);
}
#endif

int main(int argc, char **argv)
{
  signal(SIGPIPE, SIG_IGN);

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
