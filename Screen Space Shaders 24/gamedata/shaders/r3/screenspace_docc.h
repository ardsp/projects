/**
 * @ Version: SCREEN SPACE SHADERS - UPDATE 24
 * @ Description: Disocclusion & Temporal accumulation
 * @ Modified time: 2026-11-18 23:27:49
 * @ Author: https://www.moddb.com/members/ascii1457
 * @ Mod: https://www.moddb.com/mods/stalker-anomaly/addons/screen-space-shaders
 */

#include "screenspace_materials.h"

float4x4 m_prev_to_curr; // Previous view space -> Current view space

Texture2D s_prev_pos;

struct DoccData
{
	float3 P;
	float3 N;
	float3 MV;
	float2 tc;
	float4 Curr;
	Texture2D Prev;

	bool UseHistory;
	int HistoryIdx;
};

float4 ssfx_disocclusion(DoccData Data, int2 PixVel, float Scale, inout float History)
{
	// Early exit. ( Sky )
	if (is_sky(Data.P.z))
		return Data.Curr;
	
	// HUD id
	float IsHud = ssfx_check_MATID(Data.MV.z, SSFX_MAT_HUD);

	// Velocity
	// Pixels normalized to a 1080p reference
	float vel_px = length( Data.MV.xy * screen_res.xy ) * (1080.0f / screen_res.y);
	float vel = clamp(vel_px / lerp(PixVel.x, PixVel.y, saturate(Data.P.z * 0.02)), 0, 0.5);

	// Prev Position + Reprojection UV
	float2 rep_tc = Data.tc - Data.MV.xy;
	float prev_z = s_prev_pos.SampleLevel( smp_nofilter, rep_tc, 0 ).z;

	// Reconstruct the previous view space position using the reprojected pixel
	float2 prev_Pos2D = rep_tc * screen_res.xy;
	float3 prev_P = float3( prev_z * ( prev_Pos2D * pos_decompression_params.zw - pos_decompression_params.xy ), prev_z );

	// Previous view space -> Current view space
	if (!IsHud)
		prev_P = mul( m_prev_to_curr, float4(prev_P, 1.0f) ).xyz;

	// Disocclusion
	float depth_threshold = abs(prev_P.z - Data.P.z) > 10 ? 0.24f : 0; // Max depth diff
	float plane_dist = abs( dot( Data.N, prev_P - Data.P ) );  	
	float docc = smoothstep( 0.0f, Data.P.z * (0.25 - depth_threshold), plane_dist );

	// Previous frame + Reprojection UV + Noise
	float4 prev = Data.Prev.Sample(smp_rtlinear, (Data.tc - Data.MV.xy) / Scale.xx);

	// Offscreen check	
	float outoffsrc = any((Data.tc - Data.MV.xy) < 0) + any((Data.tc - Data.MV.xy) > 1.0);

	// Disocclusion history
	if (Data.UseHistory)
		History = lerp(docc + outoffsrc, prev[Data.HistoryIdx], 0.6);

	// 0 Current frame ~ 1 Prev frame
	float4 weight = 0;

	// invalidate the history if difference is high. ( Per channel )
	float4 spread = abs(ddx_fine(Data.Curr)) + abs(ddy_fine(Data.Curr));
	float4 shadow_reject = saturate((abs(Data.Curr - prev) - spread) * (0.1f + IsHud * 0.4));

	// SSS weight
	weight = saturate(0.95f - (outoffsrc.xxxx + docc.xxxx + vel.xxxx + shadow_reject + History * 2));

	return lerp(Data.Curr.xyzw, prev.xyzw, weight.xyzw);
}