/**
 * @ Version: SCREEN SPACE SHADERS - UPDATE 20
 * @ Description: Terrain Shader ( Shadows )
 * @ Modified time: 2026-11-11 23:01:38
 * @ Author: https://www.moddb.com/members/ascii1457
 * @ Mod: https://www.moddb.com/mods/stalker-anomaly/addons/screen-space-shaders
 */

uniform float4 ssfx_terrain_pom;

#include "common.h"
#include "settings_screenspace_TERRAIN.h"

struct 	a2v
{
	float4 P : POSITION; // Object-space position
};

//////////////////////////////////////////////////////////////////////////////////////////
// Vertex
v2p_shadow_direct main ( a2v I )
{
	v2p_shadow_direct	O;

	// Apply a small offset to avoid the Parallax depth offset.
	float4 pos = I.P;
	pos.y -= TERRAIN_POM_PLANE * ssfx_terrain_pom.z * 10;

	O.hpos 	= mul		(m_WVP,	pos	);


#ifndef USE_HWSMAP
	O.depth = O.hpos.z;
#endif
 	return	O;
}
FXVS;
