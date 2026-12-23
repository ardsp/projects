/**
 * @ Version: SCREEN SPACE SHADERS - UPDATE 24
 * @ Description: HUD ( RM_SKINNING_2B )
 * @ Modified time: 2026-06-02 00:57:53
 * @ Author: https://www.moddb.com/members/ascii1457
 * @ Mod: https://www.moddb.com/mods/stalker-anomaly/addons/screen-space-shaders
 */

#include "skin.h"

struct 	v2p_hud
{
	float4	hpos : SV_Position;
};

v2p_hud _main( v_model I )
{
	v2p_hud O;

	O.hpos = mul( m_WVP, I.P );

 	return O;
}

v2p_hud main(v_model_skinned_2 v) { return _main(skinning_2(v)); }

FXVS;