// Resident runner for single-package Lite LLM models on the Playground phone.
#include <chrono>
#include <condition_variable>
#include <deque>
#include <iostream>
#include <mutex>
#include <string>
#include <thread>
#include <vector>
#include "llm/llm.h"

struct StreamSink {
  std::mutex mtx;
  std::condition_variable cv;
  std::deque<std::string> tokens;
  bool done = false;
  MSLLMStatus generate_status{};
  MSLLMFinishReason final_reason = kMSLLM_RUNNING;
  std::chrono::steady_clock::time_point t_start, t_last;
  unsigned prefill_tokens = 0, decode_tokens = 0;
  double prefill_ms = 0, decode_ms = 0;
};

static void OnStreamToken(const char *piece, MSLLMFinishReason reason, void *context) {
  auto &sink = *static_cast<StreamSink *>(context);
  std::lock_guard<std::mutex> guard(sink.mtx);
  if (piece && *piece) sink.tokens.emplace_back(piece);
  sink.final_reason = reason;
  sink.cv.notify_one();
}

#define KANBAN_DENSE
#include "experimental/resident_server.inc"

int main(int argc, char **argv) {
  if (argc != 2) return 2;
  const auto start = std::chrono::steady_clock::now();
  auto model = MSLLMCreateModel();
  if (!model || MSLLMBuildModel(model, argv[1]) != kMSLLM_SUCCESS) return 3;
  const auto elapsed = std::chrono::steady_clock::now() - start;
  return KanbanServe(model, std::chrono::duration<double, std::milli>(elapsed).count());
}
