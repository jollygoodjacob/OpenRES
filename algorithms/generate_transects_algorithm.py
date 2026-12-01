# OpenRES: Open Riverine Ecosystem Synthesis
# Copyright (C) 2025  Jacob Nesslage
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

from qgis.core import (
    Qgis,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterFeatureSink,
    QgsProcessingParameterNumber,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsWkbTypes,
    QgsSpatialIndex,
    QgsField,
    QgsFields,
    QgsFeatureSink,
    QgsProcessingContext,
    QgsProcessingFeedback,
    QgsProcessingOutputVectorLayer,
    QgsVectorLayer,
    QgsFeatureRequest,
    QgsProcessingUtils
)

#To ensure QGIS 4.XX compatibility
from qgis.PyQt.QtCore import QMetaType

try:
    INT = QMetaType.Type.Int
    DOUBLE = QMetaType.Type.Double
    STRING = QMetaType.Type.QString
    BOOL = QMetaType.Type.Bool
    LONG_LONG = QMetaType.Type.LongLong
except AttributeError:
    from qgis.PyQt.QtCore import QVariant
    INT = QVariant.Int
    DOUBLE = QVariant.Double
    STRING = QVariant.String
    BOOL = QVariant.Bool
    LONG_LONG = QVariant.LongLong
    
from qgis.PyQt.QtGui import QColor
from .icon_utils import openres_icon
import math


class GenerateTransectsAlgorithm(QgsProcessingAlgorithm):
    RIVER_LAYER = 'RIVER_LAYER'
    LINE_LAYER = 'LINE_LAYER'
    EXTENSION_INCREMENT = 'EXTENSION_INCREMENT'
    MAX_LENGTH = 'MAX_LENGTH'
    TRANSECTS = 'TRANSECTS'
    CENTER_POINTS = 'CENTER_POINTS'
    OUTPUT_STREAM = 'OUTPUT_STREAM'



    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(self.RIVER_LAYER, "River Network Layer"))
        self.addParameter(QgsProcessingParameterFeatureSource(self.LINE_LAYER, "Valley Margins Layer"))
        self.addParameter(QgsProcessingParameterNumber(self.EXTENSION_INCREMENT, "Extension Increment (m)", defaultValue=250))
        self.addParameter(QgsProcessingParameterNumber(self.MAX_LENGTH, "Max Length (m)", defaultValue=50000))
        self.addParameter(QgsProcessingParameterFeatureSink(self.TRANSECTS, "Transects"))
        self.addParameter(QgsProcessingParameterFeatureSink(self.CENTER_POINTS, "[1] Segment Centers"))
        self.addParameter(QgsProcessingParameterFeatureSink(self.OUTPUT_STREAM, "[1] River Network"))

    def name(self):
        return "generate_transects"

    def displayName(self):
        return "[1] Generate Transects"

    def group(self):
        return "Feature Extraction"

    def groupId(self):
        return "feature_extraction"

    def icon(self):
        return openres_icon("openres_provider.png")

    def shortHelpString(self):
        return (
            "Generates perpendicular transects for each river segment by extending lines "
            "from the segment midpoint until intersections with the valley margins are found on "
            "both sides.\n\n"
            "Inputs:\n"
            "• River Network Layer: line features (one transect per feature)\n"
            "• Valley Margins Layer: boundary lines used to stop transect extension\n"
            "• Extension Increment (m): step size used while extending outward for intersection checks\n"
            "• Max Length (m): maximum extension distance per side\n\n"
            "Outputs:\n"
            "• Transects: multiline features with attributes t_ID, left_n, right_n\n"
            "• Segment Centers: midpoint point features with attribute t_ID\n"
            "• River Network: copy of the input river network with t_ID added/updated\n\n"
            "Notes:\n"
            "• Transects are only created when ≥2 intersections are found on BOTH sides. These intersections "
            "represent the valley bottom margin (1st intersection) and the valley margin (2nd intersection)\n"
            "• The input river layer is not edited in place; an updated output copy is created instead. This layer should be used in all subsequent inputs to OpenRES, as it contains the t_ID for each river segment."
        )


    def createInstance(self):
        return GenerateTransectsAlgorithm()


    def processAlgorithm(self, parameters, context: QgsProcessingContext, feedback: QgsProcessingFeedback):
        river_layer = self.parameterAsSource(parameters, self.RIVER_LAYER, context)
        river_vector_layer = self.parameterAsVectorLayer(parameters, self.RIVER_LAYER, context)
        lines_layer = self.parameterAsSource(parameters, self.LINE_LAYER, context)
        extension_increment = self.parameterAsInt(parameters, self.EXTENSION_INCREMENT, context)
        max_length = self.parameterAsInt(parameters, self.MAX_LENGTH, context)

        # Output fields for transects and center points
        river_fields = QgsFields()
        river_fields.append(QgsField("t_ID", INT))
        river_fields.append(QgsField("left_n", INT))
        river_fields.append(QgsField("right_n", INT))

        center_fields = QgsFields()
        center_fields.append(QgsField("t_ID", INT))

        # Output fields for copied river network
        output_stream_fields = QgsFields()
        for field in river_layer.fields():
            output_stream_fields.append(field)
        if output_stream_fields.indexFromName("t_ID") == -1:
            output_stream_fields.append(QgsField("t_ID", INT))

        original_t_id_index = river_layer.fields().indexFromName("t_ID")
        output_t_id_index = output_stream_fields.indexFromName("t_ID")

        (transect_sink, transect_dest_id) = self.parameterAsSink(
            parameters, self.TRANSECTS, context,
            river_fields, QgsWkbTypes.MultiLineString, river_layer.sourceCrs()
        )
        (center_sink, center_dest_id) = self.parameterAsSink(
            parameters, self.CENTER_POINTS, context,
            center_fields, QgsWkbTypes.Point, river_layer.sourceCrs()
        )
        (stream_sink, stream_dest_id) = self.parameterAsSink(
            parameters, self.OUTPUT_STREAM, context,
            output_stream_fields, river_layer.wkbType(), river_layer.sourceCrs()
        )

        lines_index = QgsSpatialIndex(lines_layer.getFeatures())
        feature_count = river_layer.featureCount()

        # Store successful transect IDs by river feature id
        t_id_by_fid = {}

        for i, river_feature in enumerate(river_layer.getFeatures()):
            if feedback.isCanceled():
                break

            if feature_count > 0:
                feedback.setProgress(int(i / feature_count * 100))

            river_geom = river_feature.geometry()
            if river_geom is None or river_geom.isNull():
                continue

            midpoint = river_geom.interpolate(river_geom.length() / 2).asPoint()
            center_distance = river_geom.length() / 2
            delta = min(500, center_distance - 1)
            pt_before = river_geom.interpolate(center_distance - delta).asPoint()
            pt_after = river_geom.interpolate(center_distance + delta).asPoint()
            perpendicular_angle = self.calculate_perpendicular_angle(pt_before, pt_after)

            # LEFT
            left_geom, left_intersections = self.extend_until_intersections(
                midpoint, perpendicular_angle, lines_layer, lines_index, -1, extension_increment, max_length
            )
            # RIGHT
            right_geom, right_intersections = self.extend_until_intersections(
                midpoint, perpendicular_angle, lines_layer, lines_index, 1, extension_increment, max_length
            )

            if len(left_intersections) >= 2 and len(right_intersections) >= 2:
                full_transect = QgsGeometry.fromPolylineXY(
                    left_geom.asPolyline() + right_geom.asPolyline()[1:]
                )

                t_id = i  # Assign unique ID
                t_id_by_fid[river_feature.id()] = t_id

                # Create transect feature
                t_feat = QgsFeature(river_fields)
                t_feat.setGeometry(full_transect)
                t_feat.setAttributes([t_id, len(left_intersections), len(right_intersections)])
                transect_sink.addFeature(t_feat, QgsFeatureSink.FastInsert)

                # Create center point feature
                c_feat = QgsFeature(center_fields)
                c_feat.setGeometry(QgsGeometry.fromPointXY(midpoint))
                c_feat.setAttributes([t_id])
                center_sink.addFeature(c_feat, QgsFeatureSink.FastInsert)

        # Write copied river network with t_ID values
        for river_feature in river_layer.getFeatures():
            out_feat = QgsFeature(output_stream_fields)
            out_feat.setGeometry(river_feature.geometry())

            attrs = list(river_feature.attributes())
            new_t_id = t_id_by_fid.get(river_feature.id(), None)

            if original_t_id_index != -1:
                attrs[original_t_id_index] = new_t_id
            else:
                attrs.append(new_t_id)

            out_feat.setAttributes(attrs)
            stream_sink.addFeature(out_feat, QgsFeatureSink.FastInsert)

        transect_layer = context.getMapLayer(transect_dest_id)
        if transect_layer:
            symbol = transect_layer.renderer().symbol()
            symbol.setColor(QColor(255,96,17))  # orange
            if symbol.symbolLayerCount() > 0:
                symbol.symbolLayer(0).setWidth(1.0) # 1 mm
            transect_layer.triggerRepaint()
            feedback.pushInfo("Applied orange symbology to transects.")

        center_layer = context.getMapLayer(center_dest_id)
        if center_layer:
            symbol = center_layer.renderer().symbol()
            symbol.setColor(QColor(0,0,255))  # blue
            symbol.setSize(3.0) # 3 mm
            center_layer.triggerRepaint()
            feedback.pushInfo("Applied blue symbology to segment centers.")

        stream_layer = context.getMapLayer(stream_dest_id)
        if stream_layer:
            base_name = river_vector_layer.name() if river_vector_layer is not None else "river_network"
            stream_layer.setName(f"{base_name}")
            feedback.pushInfo(f"Named updated river output: {base_name}")

        return {
            self.TRANSECTS: transect_dest_id,
            self.CENTER_POINTS: center_dest_id,
            self.OUTPUT_STREAM: stream_dest_id
        }



    def calculate_perpendicular_angle(self, line_start, line_end):
        dx = line_end.x() - line_start.x()
        dy = line_end.y() - line_start.y()
        angle = math.atan2(dy, dx) * 180 / math.pi
        if angle < 0:
            angle += 360
        return angle + 90

    def find_intersections(self, transect_line, spatial_index, lines_layer, tolerance=1e-3):
        candidate_ids = spatial_index.intersects(transect_line.boundingBox())
        intersections = []

        for fid in candidate_ids:
            line_feature = next(lines_layer.getFeatures(QgsFeatureRequest(fid)))
            line_geom = line_feature.geometry()

            if transect_line.intersects(line_geom):
                result = transect_line.intersection(line_geom)

                if not result.isEmpty():
                    if result.isMultipart():
                        points = result.asMultiPoint()
                    elif result.type() == QgsWkbTypes.PointGeometry:
                        points = [result.asPoint()]
                    elif result.type() == QgsWkbTypes.MultiPointGeometry:
                        points = result.asMultiPoint()
                    elif result.type() == QgsWkbTypes.GeometryCollection:
                        points = []
                        for i in range(result.numGeometries()):
                            part = result.geometryN(i)
                            if part.type() == QgsWkbTypes.PointGeometry:
                                points.append(part.asPoint())
                    else:
                        continue

                    for pt in points:
                        if all(pt.distance(existing) > tolerance for existing in intersections):
                            intersections.append(pt)

        return intersections

    def extend_until_intersections(self, midpoint, angle, lines_layer, spatial_index, direction, increment, max_length, tolerance=1e-3):
        length = 0
        intersections = []
        geom = None

        while len(intersections) < 2 and length < max_length:
            length += increment
            dx = math.cos(math.radians(angle)) * length
            dy = math.sin(math.radians(angle)) * length
            endpoint = QgsPointXY(midpoint.x() + direction * dx, midpoint.y() + direction * dy)
            if direction == -1:
                transect = QgsGeometry.fromPolylineXY([endpoint, midpoint])
            else:
                transect = QgsGeometry.fromPolylineXY([midpoint, endpoint])
            # Each pass re-intersects the whole ray, so this is the complete set so far.
            # Replace rather than accumulate: recomputed copies of one crossing drift ~1e-8 m.
            intersections = self.find_intersections(transect, spatial_index, lines_layer, tolerance)
            #new_pts = self.find_intersections(transect, spatial_index, lines_layer,tolerance)
            #intersections.extend([i for i in new_pts if i not in intersections])
            geom = transect

        return geom, intersections
