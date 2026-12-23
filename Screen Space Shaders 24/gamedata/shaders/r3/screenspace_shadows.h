/**
 * @ Version: SCREEN SPACE SHADERS - UPDATE 24
 * @ Description: SSS implementation
 * @ Modified time: 2026-11-23 18:08:12
 * @ Author: https://www.moddb.com/members/ascii1457
 * @ Mod: https://www.moddb.com/mods/stalker-anomaly/addons/screen-space-shaders
 */

uniform float4 ssfx_timedelta; // x = delta | y = Device.dwFrame
uniform float4 ssfx_sss; // Dir Len, Omni Len, Grass Shadows, -

#include "screenspace_common.h"
#include "screenspace_materials.h"

#include "settings_screenspace_SSS.h"

Texture2D s_pos_special;
Texture2D s_motion_vectors;

static const int SSFX_DIRECT_MODE = 0;
static const int SSFX_OMNI_MODE = 4;

// SSS ray settings [ x = Thickness | y = Length | z = Depth tolerance | w = Far multiplier | w = Far multiplier ) ]
static const float4 SSS_SETUP_GET[8] =
{
	// Direct
	float4(0.05f, 0.10f, 0.50f, 20.0f),	// Scene
	float4(0.20f, 1.00f, 0.10f, 20.0f),	// Flora
	float4(0.20f, 1.00f, 0.50f, 20.0f),	// Terrain
	float4(1.00f, 0.10f, 0.00f,  1.0f),	// HUD

	// Omni
	float4(0.05f, 0.10f, 0.50f, 1.0f),	// Scene
	float4(1.00f, 0.75f, 0.10f, 1.0f),	// Flora
	float4(0.20f, 0.75f, 0.50f, 1.0f),	// Terrain
	float4(1.00f, 0.09f, 0.00f, 1.0f),	// HUD
};

float SSFX_DoSSS(float4 P, float dz_px, float2 tc, float3 L, float matID, int SetupNum, float LenMul, int STEPS, uint iSample)
{
	// Light vector
	float3 L_dirpos = L;

	// Material conditions...	
	bool IsTerrain = ssfx_check_MATID(matID, SSFX_MAT_TERRAIN);
	bool IsFlora = ssfx_check_MATID(matID, SSFX_MAT_FLORA);
	bool IsHUD = ssfx_check_MATID(matID, SSFX_MAT_HUD);

	// Select Type of Position to sample ( Wihtout HUD or with HUD )
	int Index = !IsHUD ? 1 : 2;

	// Setup scene
	float4 ray_set = SSS_SETUP_GET[max(max((int)IsFlora * 1, (int)IsTerrain * 2), (int)IsHUD * 3) + SetupNum];

	// Thickness and length factor ( Far shadows )
	float far_factor = saturate((length(P.xyz) - 80) * 0.01f);

	float ray_detail	= G_SSS_DETAIL + dz_px * ray_set.z * (!IsHUD);
	float ray_thick		= lerp(ray_set.x, ray_set.w * 0.5, far_factor);
	float ray_len		= lerp(ray_set.y, ray_set.w * 1.0, far_factor);
	float ray_dist 		= ray_len * LenMul;

	// Fix black shadow when light is behind the camera. Test Omni?
	if (L_dirpos.z < 0)
		ray_dist = min(ray_dist, max(P.z - 0.05f, 0.0f) / -L_dirpos.z);

	// Noise
	float noise = SSFX_IGN_Noise(tc * screen_res.xy, ssfx_timedelta.y);

	// Init SSFX Ray
	RayTrace sss_ray = SSFX_ray_init(P.xyz, L_dirpos, ray_dist, STEPS, noise);

	[unroll (STEPS)]
	for (int i = 0; i < STEPS; i++)
	{
		// Break the march if ray go out of screen...
		if (!SSFX_is_valid_uv(sss_ray.r_pos))
			return 1;

		// Sample current ray pos ( x = difference | y = sample depth | z = current ray len )
		float4 Pos = s_pos_special.SampleLevel(smp_nofilter, sss_ray.r_pos, 0);

		// This is the same code from SSFX_ray_intersect(), but we select the channel of the depth dynamically
		float len = length(sss_ray.r_pos - sss_ray.r_start);
		float alpha = len / sss_ray.r_length;
		float d_ray = (sss_ray.z_start * sss_ray.z_end) / lerp(sss_ray.z_end, sss_ray.z_start, alpha);		
		float d_scene = Pos[Index];
		
		float3 depth_ray = float3(d_ray.x - d_scene, d_scene, len);

		float ssfx_id = Pos.w; // The s_pos_special include the SSFX_MAT_ID at .w

		// Check depth difference
		float diff = depth_ray.x;
		
		// No Sky
		if (depth_ray.y <= SKY_EPS || ssfx_check_MATID(ssfx_id, SSFX_MAT_ICE))
			return 1;

		// Disable interaction between HUD and any other element
		if (IsHUD && !ssfx_check_MATID(ssfx_id, SSFX_MAT_HUD))
			return 1;

		// Negative: Ray is closer to the camera ( not occluded )
		// Positive: Ray is beyond the depth sample ( occluded )
		if (diff > ray_detail && diff < ray_thick)
		{
			float t = (i + noise) / STEPS;
			return 1.0f - G_SSS_INTENSITY * (1.0f - smoothstep(0.5f, 1.0f, t));
		}

		// Step the ray
		sss_ray.r_pos += sss_ray.r_step;
	}

	return 1;
}

// Direct Light
float SSFX_ScreenSpaceShadows(float4 P, float dz_px, float2 tc, float matID, uint iSample)
{	
	// Setup Light
	float3 L = -L_sun_dir_e;
	float LenSetup = ssfx_sss.x;

	return SSFX_DoSSS(P, dz_px, tc, L, matID, SSFX_DIRECT_MODE, LenSetup, SSFX_SSS_DIR_QUALITY, iSample);
}

// Spot Light
float SSFX_ScreenSpaceShadows_Point(float4 P, float dz_px, float2 tc, float3 LightPos, float matID, uint iSample)
{
	// Setup Light
	float3 L = -normalize(P.xyz - LightPos);
	float LenSetup = ssfx_sss.y;

	return SSFX_DoSSS(P, dz_px, tc, L, matID, SSFX_OMNI_MODE, LenSetup, SSFX_SSS_OMNI_QUALITY, iSample);
}