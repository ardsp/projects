function normal(shader, t_base, t_second, t_detail)
	shader	:begin		("ssfx_3dss_mask","ssfx_3dss_mask")
			:zb			(true,false)

	shader:dx10sampler	("smp_nofilter")
end