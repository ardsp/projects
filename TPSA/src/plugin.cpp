#include "F4SE/F4SE.h"
#include "RE/Fallout.h"

namespace
{
    constexpr auto kPluginName = "TPSA";
    constexpr std::uint32_t kPluginVersion = 1;
}

F4SE_PLUGIN_QUERY(const F4SE::QueryInterface* a_f4se, F4SE::PluginInfo* a_info)
{
    if (a_f4se == nullptr || a_info == nullptr) {
        return false;
    }

    a_info->infoVersion = F4SE::PluginInfo::kVersion;
    a_info->name = kPluginName;
    a_info->version = kPluginVersion;

    // This first prototype intentionally supports only the user's exact runtime.
    // Do not load on Next-Gen, Anniversary Edition, or VR.
    if (a_f4se->IsEditor()) {
        return false;
    }

    return a_f4se->RuntimeVersion() == F4SE::RUNTIME_1_10_163;
}

F4SE_PLUGIN_LOAD(const F4SE::LoadInterface* a_f4se)
{
    if (a_f4se == nullptr) {
        return false;
    }

    F4SE::Init(a_f4se);

    // Stage 1 only: prove that the native plugin loads on 1.10.163.
    // Scene-graph inspection and transform changes are deliberately not
    // installed until the correct animated parent node and update timing
    // have been identified in-game.
    return true;
}
