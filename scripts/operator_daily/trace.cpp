// CANN 9.2.0 on Kirin 9030 has tracing off in its embedded JSON. Enable only
// the waveform switch in the replay process, without changing the installed DDK.
#include <dlfcn.h>
#include <nlohmann/json.hpp>
#include <memory>
#include <stdexcept>

namespace DvcConfig { class Cfg; }
using Config = std::shared_ptr<DvcConfig::Cfg>;
using Json = nlohmann::json;

extern "C" Config configure(const Json &defaults) asm(CONFIG_SYMBOL);
extern "C" Config configure(const Json &defaults)
{
    auto library = dlopen("libmodel_itf.so", RTLD_NOW | RTLD_NOLOAD);
    if (!library) throw std::runtime_error(dlerror());
    auto create = reinterpret_cast<Config (*)(const Json &)>(dlsym(library, CONFIG_SYMBOL));
    if (!create) throw std::runtime_error(dlerror());
    if (defaults.at("Project").at("name") != "kirin9030") throw std::runtime_error("Unexpected CAModel");
    auto settings = defaults;
    settings.at("STAT").at("aicore_trace_enable") = true;
    return create(settings);
}
