/**
 * @ Version: SCREEN SPACE SHADERS - UPDATE 24
 * @ Description: HUD ( RM_SINGLE )
 * @ Modified time: 2026-06-04 07:08:07
 * @ Author: https://www.moddb.com/members/ascii1457
 * @ Mod: https://www.moddb.com/mods/stalker-anomaly/addons/screen-space-shaders
 */

#include "skin.h"

struct 	v2p_hud
{
	float4	hpos : SV_Position;
};

v2p_hud _main( v_model I, float3 psp )
{
	v2p_hud O;

	O.hpos = mul( m_WVP, I.P );

	return O;
}

v2p_hud main(v_model v) { return _main(v, 0); }

FXVS;