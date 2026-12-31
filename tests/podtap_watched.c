/*
 * podtap, unchanged, but it also writes to stderr every click that is already in
 * the sound when Core Audio hands it over: "RAW <sample before> <sample after>".
 *
 * tests/test_mac.py needs this because GitHub's virtual Macs drop sound now and
 * then. With it, the test can tell their clicks from ours, and allow none of ours.
 */
#include <AudioToolbox/AudioToolbox.h>
#include <math.h>
#include <stdio.h>

static void watch(AudioQueueBufferRef buffer)
{
  static int before;
  const float *s = buffer->mAudioData;
  for (UInt32 i = 0; i + 1 < buffer->mAudioDataByteSize / sizeof(float); i += 2)
    {
      int now = (int)lrintf(s[i] * 32768); // Left; the test plays the same on both
      if (abs(now - before) > 530)
        fprintf(stderr, "RAW %d %d\n", before, now);
      before = now;
    }
}

// on_input() gives each buffer back when it is done with it, not having changed it.
// That is the moment to look. (A macro is not expanded again inside itself.)
#define AudioQueueEnqueueBuffer(queue, buffer, n, d) \
  (watch(buffer), AudioQueueEnqueueBuffer(queue, buffer, n, d))
#include "../src/podtap.c"
