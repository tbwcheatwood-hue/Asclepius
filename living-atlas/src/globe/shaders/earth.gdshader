shader_type spatial;
render_mode cull_disabled, unshaded;

// Earth surface: equirectangular albedo, terrain relief from the basemap,
// day/night terminator with a warm night-side glow, drifting cloud bands and a
// thin scattered-light limb.
//
// Everything here is derived from the shipped public-domain basemap and two
// uniforms the app sets (sun direction, night glow). No extra texture is
// downloaded, and nothing is presented as a measurement: the glow is
// decoration that scales with how many sites are in the current window.

uniform sampler2D albedo_tex : source_color, filter_linear_mipmap, repeat_enable;
uniform sampler2D ocean_mask : filter_linear_mipmap, repeat_enable, hint_default_black;
uniform vec3 sun_dir = vec3(0.28, 0.34, -0.90);
uniform float night_floor : hint_range(0.0, 0.4) = 0.075;
uniform float terminator_softness : hint_range(0.01, 0.6) = 0.16;
uniform float day_gain : hint_range(0.5, 2.0) = 1.04;
uniform float ocean_cool : hint_range(0.0, 1.0) = 0.55;
uniform float atmosphere_tint : hint_range(0.0, 1.0) = 0.22;
uniform float relief_strength : hint_range(0.0, 4.0) = 1.6;
uniform float night_glow : hint_range(0.0, 1.0) = 0.0;
uniform float cloud_amount : hint_range(0.0, 1.0) = 0.35;
uniform float cloud_scale = 120.0;
uniform float cloud_speed = 0.02;
uniform vec3 cloud_color : source_color = vec3(0.94, 0.96, 1.0);

varying vec3 v_world_normal;
varying vec3 v_world_pos;

float hash(vec2 p) {
	return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);
}

float value_noise(vec2 p) {
	vec2 i = floor(p);
	vec2 f = fract(p);
	vec2 u = f * f * (3.0 - 2.0 * f);
	float a = hash(i);
	float b = hash(i + vec2(1.0, 0.0));
	float c = hash(i + vec2(0.0, 1.0));
	float d = hash(i + vec2(1.0, 1.0));
	return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
}

float fbm(vec2 p) {
	float value = 0.0;
	float amplitude = 0.5;
	for (int i = 0; i < 4; i++) {
		value += amplitude * value_noise(p);
		p *= 2.02;
		amplitude *= 0.5;
	}
	return value;
}

void vertex() {
	v_world_normal = normalize((MODEL_MATRIX * vec4(NORMAL, 0.0)).xyz);
	v_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
}

void fragment() {
	vec2 texel = vec2(1.0 / 4096.0, 1.0 / 2048.0);
	vec3 base = texture(albedo_tex, UV).rgb;
	float ocean = clamp(texture(ocean_mask, UV).r, 0.0, 1.0);

	// Relief: the luminance gradient of the basemap is a cheap stand-in for a
	// normal map. It only bends the light; it does not invent height.
	float lum_l = dot(texture(albedo_tex, UV - vec2(texel.x, 0.0)).rgb, vec3(0.299, 0.587, 0.114));
	float lum_r = dot(texture(albedo_tex, UV + vec2(texel.x, 0.0)).rgb, vec3(0.299, 0.587, 0.114));
	float lum_d = dot(texture(albedo_tex, UV - vec2(0.0, texel.y)).rgb, vec3(0.299, 0.587, 0.114));
	float lum_u = dot(texture(albedo_tex, UV + vec2(0.0, texel.y)).rgb, vec3(0.299, 0.587, 0.114));
	vec3 relief = vec3((lum_l - lum_r) * 6.0, (lum_d - lum_u) * 6.0, 0.0) * relief_strength * (1.0 - ocean);
	vec3 normal = normalize(v_world_normal + (TANGENT * relief.x) + (BINORMAL * relief.y));

	// Slight cool cast on water, slight warm lift on land.
	vec3 tinted = mix(base * vec3(1.02, 1.0, 0.97), base * vec3(0.86, 0.96, 1.06), ocean * ocean_cool);

	float ndl = dot(normal, normalize(sun_dir));
	float day = smoothstep(-terminator_softness, terminator_softness, ndl);

	vec3 lit = tinted * mix(night_floor, day_gain, day);

	// Night side: a faint warm glow on land, scaled by the sites in the window.
	float night = 1.0 - day;
	lit += vec3(1.0, 0.72, 0.36) * night * night_glow * 0.55 * (1.0 - ocean * 0.75);

	// Cloud bands: slow procedural bands, faded where they would cover the limb.
	if (cloud_amount > 0.001) {
		// Fine-grained wisps: high cell count, sparse threshold, low opacity. The
		// bands drift slowly eastward and fade at the poles, where an
		// equirectangular UV stretches.
		vec2 cloud_uv = UV * vec2(cloud_scale, cloud_scale * 0.5) + vec2(TIME * cloud_speed, 0.0);
		float n = fbm(cloud_uv);
		float cloud = smoothstep(0.58, 0.94, n);
		float pole_fade = smoothstep(0.0, 0.12, min(UV.y, 1.0 - UV.y));
		vec3 view_dir_c = normalize(CAMERA_POSITION_WORLD - v_world_pos);
		float facing = clamp(dot(normal, view_dir_c), 0.0, 1.0);
		float cloud_alpha = cloud * cloud_amount * 0.38 * pole_fade * mix(1.0, 0.4, 1.0 - facing);
		lit = mix(lit, cloud_color * mix(0.35, 1.0, day), cloud_alpha);
	}

	// A thin blue line of scattered light along the limb, brighter on the day side.
	vec3 view_dir = normalize(CAMERA_POSITION_WORLD - v_world_pos);
	float limb = pow(1.0 - clamp(dot(v_world_normal, view_dir), 0.0, 1.0), 3.0);
	lit += vec3(0.20, 0.42, 0.78) * limb * atmosphere_tint * mix(0.25, 1.0, day);

	ALBEDO = lit;
}
