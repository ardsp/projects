/**
 * @ Version: SCREEN SPACE SHADERS - UPDATE 24
 * @ Description: Main file - Materials
 * @ Modified time: 2026-11-15 02:04:49
 * @ Author: https://www.moddb.com/members/ascii1457
 * @ Mod: https://www.moddb.com/mods/stalker-anomaly/addons/screen-space-shaders
 */

#ifndef SSFX_MATERIALS_LOADED

	#define SSFX_MATERIALS_LOADED

	static const float SSFX_MAT_HUD = 1.0; 

	static const float SSFX_MAT_FLORA = -0.5; 

	static const float SSFX_MAT_TERRAIN = -0.3;
	static const float SSFX_MAT_WATER = -0.2; 
	static const float SSFX_MAT_ICE = -0.1;

	bool ssfx_check_MATID(float id, float mat)
	{
		return abs(abs(id) - abs(mat)) <= 0.05f;
	}

#endif