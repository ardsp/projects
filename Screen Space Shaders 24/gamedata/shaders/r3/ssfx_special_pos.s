-- @ Version: SCREEN SPACE SHADERS - UPDATE 24
-- @ Description: Position Depth + No HUD + MatID
-- @ Author: https://www.moddb.com/members/ascii1457
-- @ Mod: https://www.moddb.com/mods/stalker-anomaly/addons/screen-space-shaders

function normal(shader, t_base, t_second, t_detail)
	shader	:begin		("stub_screen_space","ssfx_special_pos")
			:zb			(false,false)

	shader:dx10texture	("s_position",	"$user$position")
	shader:dx10texture	("s_position2",	"$user$accum")
	shader:dx10texture	("s_mat_id",	"$user$ssfx_motion_vectors")
	
	shader:dx10sampler	("smp_nofilter")
end