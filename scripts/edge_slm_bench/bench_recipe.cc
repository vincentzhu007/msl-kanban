#include "../bench_common/probe_options.h"
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cctype>
#include <cerrno>
#include <climits>
#include <cmath>
#include <cstring>
#include <string>
#include <vector>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>
#include <sys/prctl.h>
#include "llm/llm.h"

int model_context = -1;
using Clock = std::chrono::steady_clock;
double ms(Clock::time_point a, Clock::time_point b) {
  return std::chrono::duration<double, std::milli>(b-a).count();
}
long rss_kib() {
  FILE *f = fopen("/proc/self/status", "r");
  if (!f) return -1;
  char line[256]; long value = -1;
  while (fgets(line, sizeof(line), f)) {
    if (sscanf(line, "VmRSS: %ld kB", &value) == 1) break;
  }
  fclose(f); return value;
}
bool read_u32(FILE *f, uint32_t *v) { return fread(v, 4, 1, f) == 1; }
// Minimal JSON reader for the .msl manifest: objects, arrays, strings, numbers and literals.
struct JsonCursor {
  const char *p, *end;
  int depth = 0;
  void space() { while (p < end && (*p == ' ' || *p == '\n' || *p == '\r' || *p == '\t')) ++p; }
  bool eat(char c) { space(); if (p < end && *p == c) { ++p; return true; } return false; }
  bool literal(const char *word) {
    size_t n = strlen(word);
    if (static_cast<size_t>(end - p) < n || memcmp(p, word, n)) return false;
    p += n; return true;
  }
  // Reads a JSON string; escape decoding is not needed to compare keys.
  bool string(std::string *out) {
    if (!eat('"')) return false;
    out->clear();
    while (p < end && *p != '"') {
      char c = *p++;
      if (c != '\\') { *out += c; continue; }
      if (p >= end) return false;
      char e = *p++;
      if (e == 'u') {
        for (int i = 0; i < 4; ++i) { if (p >= end || !isxdigit(static_cast<unsigned char>(*p))) return false; ++p; }
        *out += '?';
      } else if (e && strchr("\"\\/bfnrt", e)) {
        *out += e;
      } else {
        return false;
      }
    }
    if (p >= end) return false;
    ++p; return true;
  }
  bool number(double *out) {
    space();
    char *stop = nullptr;
    errno = 0;
    double v = strtod(p, &stop);
    if (stop == p || stop > end || errno) return false;
    p = stop; *out = v; return true;
  }
  bool skip() {
    space();
    if (p >= end || depth > 64) return false;
    if (*p == '"') { std::string s; return string(&s); }
    if (*p == '{' || *p == '[') {
      char open = *p, close = open == '{' ? '}' : ']';
      ++p; ++depth;
      if (eat(close)) { --depth; return true; }
      do {
        std::string key;
        if (open == '{' && (!string(&key) || !eat(':'))) return false;
        if (!skip()) return false;
      } while (eat(','));
      --depth;
      return eat(close);
    }
    if (*p == 't') return literal("true");
    if (*p == 'f') return literal("false");
    if (*p == 'n') return literal("null");
    double v; return number(&v);
  }
};

// Reads dims.max_length of one graph object. *found is set when the field exists.
bool graph_max_length(JsonCursor *j, bool *is_llm, long long *value, bool *found) {
  if (!j->eat('{')) return false;
  if (j->eat('}')) return true;
  do {
    std::string key;
    if (!j->string(&key) || !j->eat(':')) return false;
    if (key == "kind") {
      std::string kind;
      j->space();
      if (j->p < j->end && *j->p == '"') { if (!j->string(&kind)) return false; *is_llm = kind == "llm"; }
      else if (!j->skip()) return false;
    } else if (key == "dims") {
      if (!j->eat('{')) { if (!j->skip()) return false; continue; }
      if (j->eat('}')) continue;
      do {
        std::string dim;
        if (!j->string(&dim) || !j->eat(':')) return false;
        if (dim == "max_length") {
          double v;
          j->space();
          if (j->p < j->end && *j->p >= '0' && *j->p <= '9') {
            if (!j->number(&v) || v != std::floor(v)) return false;
            *value = static_cast<long long>(v); *found = true;
          } else if (!j->skip()) return false;
        } else if (!j->skip()) return false;
      } while (j->eat(','));
      if (!j->eat('}')) return false;
    } else if (!j->skip()) return false;
  } while (j->eat(','));
  return j->eat('}');
}

// Context length of the manifest: dims.max_length of the "llm" graph, or of the
// only graph that declares it. Returns -1 when absent or ambiguous.
int manifest_max_length(const std::string &text) {
  JsonCursor j{text.data(), text.data() + text.size()};
  if (!j.eat('{')) return -1;
  if (j.eat('}')) return -1;
  long long llm = -1, other = -1;
  int others = 0;
  do {
    std::string key;
    if (!j.string(&key) || !j.eat(':')) return -1;
    if (key != "graphs") { if (!j.skip()) return -1; continue; }
    if (!j.eat('[')) return -1;
    if (j.eat(']')) continue;
    do {
      bool is_llm = false, found = false;
      long long value = -1;
      if (!graph_max_length(&j, &is_llm, &value, &found)) return -1;
      if (found && is_llm) llm = value;
      else if (found) { other = value; ++others; }
    } while (j.eat(','));
    if (!j.eat(']')) return -1;
  } while (j.eat(','));
  if (!j.eat('}')) return -1;
  j.space();
  if (j.p != j.end) return -1;
  long long result = llm > 0 ? llm : (others == 1 ? other : -1);
  return result > 0 && result <= INT_MAX ? static_cast<int>(result) : -1;
}

bool read_at(FILE *f, uint64_t offset, void *data, size_t size) {
  return offset <= static_cast<uint64_t>(LLONG_MAX) && fseeko(f, static_cast<off_t>(offset), SEEK_SET) == 0 &&
         fread(data, 1, size, f) == size;
}

// New .msl layout (kv_count == 0): the resource table follows the 24-byte header,
// one 88-byte entry each: name[64] | offset u64 | size u64 | access u32 | reserved u32.
// The context length lives in the "manifest.json" resource.
bool manifest_metadata(FILE *f, const unsigned char *hdr) {
  uint32_t resources; memcpy(&resources, hdr + 12, 4);
  if (resources == 0 || resources > 4096) return false;
  if (fseeko(f, 0, SEEK_END) != 0) return false;
  off_t file_size = ftello(f);
  if (file_size < 0) return false;
  uint64_t table_end = 24 + 88ull * resources;
  if (table_end > static_cast<uint64_t>(file_size)) return false;
  for (uint32_t i = 0; i < resources; ++i) {
    unsigned char entry[88];
    if (!read_at(f, 24 + 88ull * i, entry, sizeof(entry))) return false;
    if (strncmp(reinterpret_cast<char *>(entry), "manifest.json", 64)) continue;
    uint64_t offset, size;
    memcpy(&offset, entry + 64, 8); memcpy(&size, entry + 72, 8);
    if (offset < table_end || size == 0 || size > 16 * 1048576 || offset > static_cast<uint64_t>(file_size) ||
        size > static_cast<uint64_t>(file_size) - offset) return false;
    std::string text(size, '\0');
    if (!read_at(f, offset, text.data(), size)) return false;
    model_context = manifest_max_length(text);
    if (model_context > 0) printf("META npu.max_length=%d\n", model_context);
    return true;
  }
  return false;
}
bool metadata(const char *path) {
  FILE *f = fopen(path, "rb");
  if (!f) return false;
  unsigned char hdr[24];
  if (fread(hdr, 1, 24, f) != 24 || memcmp(hdr, ".MSL", 4)) { fclose(f); return false; }
  uint32_t count; memcpy(&count, hdr+8, 4);
  if (count == 0) { bool ok = manifest_metadata(f, hdr); fclose(f); return ok; }
  if (count > 1024) { fclose(f); return false; }
  for (uint32_t i=0; i<count; ++i) {
    uint32_t n, type, size;
    if (!read_u32(f,&n) || n > 4096) { fclose(f); return false; }
    std::string key(n, '\0');
    if (fread(key.data(),1,n,f)!=n || !read_u32(f,&type) || !read_u32(f,&size) || size>1048576) { fclose(f); return false; }
    std::vector<unsigned char> v(size+1,0);
    if (fread(v.data(),1,size,f)!=size) { fclose(f); return false; }
    // Emit only deployment metadata, never resource payloads or tokenizer content.
    if (key == "npu.max_length" && type == 1 && size == 4) { uint32_t x; memcpy(&x,v.data(),4); model_context = static_cast<int>(x); }
    bool allowed = key.rfind("arch.",0)==0 || key.rfind("npu.",0)==0 || key=="model.name" || key=="model.dtype" || key=="model.version";
    if (!allowed) continue;
    if (type==4) printf("META %s=%s\n",key.c_str(),v.data());
    else if (type==1 && size==4) { uint32_t x; memcpy(&x,v.data(),4); printf("META %s=%u\n",key.c_str(),x); }
    else if (type==0 && size==1) printf("META %s=%u\n",key.c_str(),v[0]);
  }
  fclose(f); return true;
}
struct Sink {
  Clock::time_point start, first, last;
  int count=0, reason=-1;
};
void callback(const char *token, MSLLMFinishReason reason, void *opaque) {
  auto *s=static_cast<Sink*>(opaque);
  if (!token) { s->reason=reason; return; }
  auto now=Clock::now();
  if (!s->count) s->first=now;
  s->last=now; ++s->count;
}
int main(int argc,char **argv) {
  ProbeOptions options;
  if (!options.parse(argc, argv)) { fprintf(stderr, "Usage: model repetitions logfile context input output\n"); return 2; }
  if(argc>=4){
    pid_t pid=fork(); if(pid<0)return 10; if(pid>0){printf("WORKER_PID %d\n",pid);return 0;}
    setsid();prctl(PR_SET_NAME,"recipe-msl",0,0,0);alarm(1800);
    if(!freopen(argv[3],"w",stdout))_exit(11);dup2(fileno(stdout),2);setvbuf(stdout,nullptr,_IONBF,0);
  }
  if (argc<2 || !metadata(argv[1])) return 2;
  if (argc==2) return 0;
  const int repeats = options.repetitions;
  if (model_context != options.context) { printf("ERROR model context mismatch: %d vs %d\n", model_context, options.context); return 2; }
  options.report();
  struct stat st{}; if (stat(argv[1],&st)) return 2;
  printf("MODEL_BYTES %lld\n",static_cast<long long>(st.st_size));
  printf("PID %d MONOTONIC_MS %.6f\n", getpid(), ms(Clock::time_point{}, Clock::now())); fflush(stdout);
  printf("WALL_MS %.6f MONOTONIC_MS %.6f\n",std::chrono::duration<double,std::milli>(std::chrono::system_clock::now().time_since_epoch()).count(),ms(Clock::time_point{},Clock::now())); fflush(stdout);
  // Process floor before first model create: statically linked runtime pages may already
  // be resident; net RAM still subtracts this same-PID baseline from later PSS.
  printf("MEMORY_BASELINE scope=before_model_create pid=%d\n",getpid());
  printf("PHASE baseline_start monotonic_ms=%.6f\n",ms(Clock::time_point{},Clock::now()));
  sleep(20);
  printf("PHASE baseline_end monotonic_ms=%.6f\n",ms(Clock::time_point{},Clock::now()));
  long before=rss_kib();
  auto init_start=Clock::now();
  auto model=MSLLMCreateModel(); if (!model) return 3;
  auto start=Clock::now(); auto status=MSLLMBuildModel(model,argv[1]);
  printf("BUILD status=%d ms=%.6f rss_before_kib=%ld rss_loaded_kib=%ld\n",status,ms(start,Clock::now()),before,rss_kib());
  if (status!=kMSLLM_SUCCESS) { MSLLMDestroyModel(&model); return 4; }
  MSLLMGenerationConfig cfg{}; cfg.max_new_tokens=options.output; cfg.do_sample=false;
  cfg.temperature=1; cfg.top_k=1; cfg.top_p=1; cfg.repetition_penalty=1;
  if (MSLLMSetGenerationConfig(model,cfg)!=kMSLLM_SUCCESS) { MSLLMDestroyModel(&model); return 5; }
  printf("INIT {\"model_init_ms\":%.6f}\n",ms(init_start,Clock::now()));
  for (int words : {options.input}) {
    std::string prompt;
    for (int i=0;i<words;++i) prompt += " hello";
    // Raw synthetic prompt, no chat template; generation budget comes from the versioned recipe protocol.
    for (int run=1;run<=repeats;++run) {
      Sink s; s.start=Clock::now();
      printf("PHASE inference run=%d monotonic_ms=%.6f\n",run,ms(Clock::time_point{},s.start)); fflush(stdout);
      status=MSLLMStreamGenerate(model,prompt.c_str(),callback,&s);
      auto end=Clock::now();
      printf("PHASE end run=%d monotonic_ms=%.6f\n",run,ms(Clock::time_point{},end));
      struct rusage ru{}; int ru_status=getrusage(RUSAGE_SELF,&ru);
      double first=s.count ? ms(s.start,s.first) : -1;
      double decode=s.count>1 ? ms(s.first,s.last) : -1;
      printf("RESULT {\"hello_repetitions\":%d,\"prompt_bytes\":%zu,\"run\":%d,\"warmup\":%s,\"status\":%d,\"finish_reason\":%d,\"output_callbacks\":%d,\"ttft_ms\":%.6f,\"decode_ms\":%.6f,\"decode_tps\":%.6f,\"total_ms\":%.6f,\"rss_after_kib\":%ld,\"process_hwm_kib\":%ld}\n",words,prompt.size(),run,run==0?"true":"false",status,s.reason,s.count,first,decode,decode>0?(s.count-1)*1000.0/decode:0.0,ms(s.start,end),rss_kib(),ru_status==0?ru.ru_maxrss:-1L);
      fflush(stdout);
      // The host validates natural EOS against the recipe's minimum on every RESULT.
      if (status!=kMSLLM_SUCCESS || (s.reason != kMSLLM_FINISHED_BY_EOS && s.count != options.output)) { MSLLMDestroyModel(&model); return 6; }

    }
  }
  auto destroy=MSLLMDestroyModel(&model);
  printf("DESTROY status=%d\n",destroy);
  return destroy==kMSLLM_SUCCESS?0:7;
}
