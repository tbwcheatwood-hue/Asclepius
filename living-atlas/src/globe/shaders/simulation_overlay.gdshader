shader_type spatial;
render_mode blend_mix, depth_draw_never, cull_back, unshaded, fog_disabled;

// Simulation overlay: the cached ocean-cost grid drawn on a thin shell over the
// globe. Red of the grid texture is the ocean fraction of that cell. Land is
// cool and faint, open water is warm and stronger, and the cell edges show the
// sampling resolution, so the picture never looks finer than the grid.
//
// This is the field the diffusion model uses. It is a model assumption about
// travel cost, not a measured route, current or voyage.

uniform sampler2D cost_tex : filter_linear, repeat_enable, hint_default_black;
uniform float strength : hint_range(0.0, 1.0) = 0.8;

varying vec3 v_world_normal;
varying vec3 v_world_pos;

void vertex() {
	v_world_normal = normalize((MODEL_MATRIX * vec4(NORMAL, 0.0)).xyz);
	v_world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
}

void fragment() {
	// Same half-turn offset as the surface shader, so the field sits on the
	// same longitudes as the basemap it was sampled from.
	vec2 map_uv = UV + vec2(0.5, 0.0);
	float water = clamp(texture(cost_tex, map_uv).r, 0.0, 1.0);

	vec3 land_tint = vec3(0.38, 0.56, 0.66);
	vec3 water_tint = vec3(1.0, 0.62, 0.24);
	vec3 colour = mix(land_tint, water_tint, smoothstep(0.0, 1.0, water));

	// Cell edges: a fine lattice at the true grid resolution.
	vec2 cells = vec2(textureSize(cost_tex, 0));
	vec2 within = fract(map_uv * cells);
	float edge = 1.0 - smoothstep(0.0, 0.07, min(min(within.x, 1.0 - within.x), min(within.y, 1.0 - within.y)));

	vec3 view_dir = normalize(CAMERA_POSITION_WORLD - v_world_pos);
	float facing = clamp(dot(v_world_normal, view_dir), 0.0, 1.0);
	float rim = smoothstep(0.0, 0.30, facing);

	float alpha = (0.04 + water * 0.40 + edge * 0.09) * strength * rim;

	ALBEDO = colour;
	ALPHA = clamp(alpha, 0.0, 0.85);
}
